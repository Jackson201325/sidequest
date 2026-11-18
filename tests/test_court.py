"""The court rule and the Jira stage map live in the package, so the crew CLI can share them with the queue."""
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sidequest import court


def ticket(status="", assigned_me=None, assignee="Unknown", prs=()):
    return SimpleNamespace(status=status, assigned_me=assigned_me, assignee=assignee, prs=list(prs))


class CourtTests(unittest.TestCase):
    def test_imports_without_the_dashboard_folder(self):
        code = "import sys; sys.path.insert(0, '.'); from sidequest import court; print(court.infer.__module__)"
        out = subprocess.run([sys.executable, "-B", "-c", code], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(), "sidequest.court", out.stderr)

    def test_infer_takes_any_object_with_the_ticket_fields(self):
        self.assertEqual(court.infer(ticket("QA Failed", assigned_me=True))[:2], ("me", "Address returned work"))
        self.assertEqual(court.infer(ticket("In Code Review", False, "Ana"))[0], "them")
        self.assertEqual(court.infer(ticket("Done"))[0], "done")

    def test_stage_normalises_the_status(self):
        self.assertEqual(court.stage(" Ready_for  QA "), 3)
        self.assertEqual(court.stage("QA Failed"), 1)
        self.assertIsNone(court.stage("Blocked"))

    def test_dashboard_uses_the_same_rule(self):
        sys.path.insert(0, str(ROOT / "ticket-tui"))
        import core
        import workflow
        self.assertIs(core.infer, court.infer)
        self.assertIs(workflow.ALIASES, court.ALIASES)
        self.assertIs(workflow.REWORK, court.REWORK)


if __name__ == "__main__":
    unittest.main()
