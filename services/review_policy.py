import re

PR_PATTERN = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)(?![0-9A-Za-z])"
)


def extract_prs(message):
    return list(dict.fromkeys(m.group(0) for m in PR_PATTERN.finditer(message)))


def get_mode(message):
    # All members of configured channels may request less permissive modes.
    match = re.search(
        r"(?im)^\s*(?:\*?notes\*?|instructions|review instructions)\s*:\s*", message
    )
    notes = message[match.end() :].lower().replace("’", "'") if match else ""
    if any(
        p in notes
        for p in (
            "don't post",
            "do not post",
            "slack only",
            "on slack",
            "no github",
            "no comments on github",
        )
    ):
        return "SLACK_ONLY"
    if any(
        p in notes
        for p in (
            "don't approve",
            "do not approve",
            "comments only",
            "approval pending",
            "no approval",
        )
    ):
        return "COMMENT_ONLY"
    # Unrecognized notes fail closed to Slack only; known formality/focus notes retain default.
    if notes and not any(
        p in notes
        for p in (
            "formality",
            "manually reviewed",
            "reviewed manually",
            "focus",
            "prioritize",
        )
    ):
        return "SLACK_ONLY"
    return "DEFAULT"


def validate_reviews(result, snapshots):
    if not isinstance(result, dict) or not isinstance(result.get("reviews"), list):
        raise ValueError("Missing reviews")
    seen = set()
    for r in result["reviews"]:
        if not isinstance(r, dict):
            raise ValueError("Invalid review")
        url = r.get("pr_url")
        if url not in snapshots or url in seen:
            raise ValueError("Unexpected or duplicate PR")
        seen.add(url)
        if r.get("head_sha") != snapshots[url]["headRefOid"]:
            raise ValueError("Reviewed SHA does not match snapshot")
        if type(r.get("review_complete")) is not bool or not isinstance(
            r.get("summary"), str
        ):
            raise ValueError("Invalid review fields")
        if not isinstance(r.get("limitations"), list) or not all(
            isinstance(v, str) for v in r["limitations"]
        ):
            raise ValueError("Invalid limitations")
        if not isinstance(r.get("comments"), list) or len(r["comments"]) > 50:
            raise ValueError("Invalid comments")
        for c in r["comments"]:
            if (
                not isinstance(c, dict)
                or c.get("severity") not in {"CRITICAL", "HIGH", "MEDIUM", "LOW"}
                or type(c.get("blocking")) is not bool
            ):
                raise ValueError("Invalid finding severity")
            if (
                not isinstance(c.get("body"), str)
                or not c["body"].strip()
                or len(c["body"]) > 8000
            ):
                raise ValueError("Invalid finding body")
            if not isinstance(c.get("path"), str) or c.get("side") not in {
                "LEFT",
                "RIGHT",
            }:
                raise ValueError("Invalid finding location")
            if c.get("line") is not None and (
                type(c["line"]) is not int or c["line"] <= 0
            ):
                raise ValueError("Invalid finding line")
    if seen != set(snapshots):
        raise ValueError("Missing PR review")
    return result["reviews"]


def decision(review):
    if not review["review_complete"]:
        return "REVIEW_INCOMPLETE"
    if any(
        c["blocking"] or c["severity"] in {"HIGH", "CRITICAL"}
        for c in review["comments"]
    ):
        return "CHANGES_REQUESTED"
    return "APPROVED_WITH_COMMENTS" if review["comments"] else "APPROVED"
