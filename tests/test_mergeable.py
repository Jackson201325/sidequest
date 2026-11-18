"""The PR collector asks GitHub whether each open PR merges cleanly (read-only)."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sidequest import github


class MergeableTests(unittest.TestCase):
    def test_open_pr_list_asks_for_mergeable_and_keeps_it(self):
        row = {"number": 5, "title": "APP-1 Fix", "headRefName": "feature/APP-1", "mergeable": "CONFLICTING"}
        with patch.object(github.tr, "run_tool", return_value=json.dumps([row])) as tool, \
                patch.object(github, "unresolved_threads_for_pr", return_value=[]):
            prs = github.list_open_prs()
        self.assertIn("mergeable", tool.call_args_list[0][0][0][tool.call_args_list[0][0][0].index("--json") + 1])
        self.assertEqual(prs[0]["mergeable"], "CONFLICTING")

    def test_a_missing_answer_is_empty(self):
        self.assertEqual(github.enrich_pr({"number": 5}, include_threads=False)["mergeable"], "")


if __name__ == "__main__":
    unittest.main()
