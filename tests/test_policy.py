import unittest
from services.review_policy import extract_prs, get_mode, decision, validate_reviews


class PolicyTests(unittest.TestCase):
    def test_urls(self):
        self.assertEqual(
            extract_prs("<https://github.com/org/repo/pull/123|PR>"),
            ["https://github.com/org/repo/pull/123"],
        )

    def test_modes(self):
        self.assertEqual(
            get_mode("Notes: Do not post comments\nShare on Slack"), "SLACK_ONLY"
        )
        self.assertEqual(get_mode("Notes: Don't approve"), "COMMENT_ONLY")
        self.assertEqual(
            get_mode("Notes: I have already reviewed manually, approve for formality"),
            "DEFAULT",
        )

    def test_decisions(self):
        self.assertEqual(
            decision({"review_complete": True, "comments": []}), "APPROVED"
        )
        self.assertEqual(
            decision(
                {
                    "review_complete": True,
                    "comments": [{"severity": "HIGH", "blocking": False}],
                }
            ),
            "CHANGES_REQUESTED",
        )
        self.assertEqual(
            decision({"review_complete": False, "comments": []}), "REVIEW_INCOMPLETE"
        )

    def test_wrong_pr(self):
        with self.assertRaises(ValueError):
            validate_reviews({"reviews": [{"pr_url": "other"}]}, {})


if __name__ == "__main__":
    unittest.main()
