"""
The PostgreSQL lifecycle job in CI builds its database from every migration.

.github/workflows/postgres-lifecycle.yml lists the migrations it applies,
by hand. When PR #15 added 0008 (papers.display_title) without adding it
there, every test in tests/test_paper_lifecycle_postgres.py failed with
"column display_title does not exist": the app's models read every
column of a table, so CI's database must have every column too.

This checks, offline, that the workflow applies every migration in
backend/migrations in order, except 0002 (it needs Supabase's storage
schema, which the throwaway database does not have).
"""
import os
import re
import sys
import unittest

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO_DIR = os.path.dirname(BACKEND_DIR)
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import tests  # noqa: E402,F401 — hermetic bootstrap, as in every test module

WORKFLOW = os.path.join(REPO_DIR, ".github", "workflows", "postgres-lifecycle.yml")
MIGRATIONS = os.path.join(BACKEND_DIR, "migrations")

#: Migrations the throwaway CI database cannot take, with the reason.
NOT_APPLIED_IN_CI = {
    "0002_storage_policies.sql": "needs Supabase's storage schema",
}

_NUMBERED = re.compile(r"^\d{4}_.+\.sql$")


class TestLifecycleWorkflowAppliesEveryMigration(unittest.TestCase):

    def setUp(self):
        if not os.path.exists(WORKFLOW):
            self.skipTest("the workflow file is not part of this checkout")
        with open(WORKFLOW, encoding="utf-8") as handle:
            self.workflow = handle.read()

    def test_every_migration_is_applied_in_order(self):
        on_disk = sorted(name for name in os.listdir(MIGRATIONS) if _NUMBERED.match(name))
        expected = [name for name in on_disk if name not in NOT_APPLIED_IN_CI]
        applied = re.findall(r"-f migrations/(\d{4}_[^\s\\]+\.sql)", self.workflow)

        self.assertEqual(
            applied,
            expected,
            "postgres-lifecycle.yml must apply every numbered migration in order "
            "(except those in NOT_APPLIED_IN_CI). Add the new one to its "
            "'Create and migrate the test database' step.",
        )

    def test_the_exceptions_still_exist(self):
        # A renamed or removed exception would silently widen what CI skips.
        for name in NOT_APPLIED_IN_CI:
            with self.subTest(name=name):
                self.assertTrue(os.path.exists(os.path.join(MIGRATIONS, name)))
                self.assertNotIn(f"migrations/{name}", self.workflow)


if __name__ == "__main__":
    unittest.main()
