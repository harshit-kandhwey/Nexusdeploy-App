import re

from ..models.user import User

# Mirrors validation.py's username charset (_USERNAME): letters/digits/./_/- , starting
# with a letter or digit. Usernames are stored lowercase, so matching is case-insensitive
# by lowercasing the captured token, not by an inline regex flag. Because '.' is a valid
# username character, "@bob." at the end of a sentence captures the trailing period rather
# than guessing it is punctuation -- resolve_mentioned_users then simply finds no such user,
# costing a missed mention on a sloppy sentence ending rather than a wrong one elsewhere.
# No mention character directly before the @: in an email address (support@example.com) the @ is not a mention.
_MENTION = re.compile(r"(?<![A-Za-z0-9._%+-])@([A-Za-z0-9][A-Za-z0-9._-]*)")


def extract_mentioned_usernames(content):
    """Unique, lowercased usernames mentioned via @username in comment text, first-seen order."""
    seen = []
    for match in _MENTION.finditer(content or ""):
        username = match.group(1).lower()
        if username not in seen:
            seen.append(username)
    return seen


def resolve_mentioned_users(content, team_id, exclude_user_id=None):
    """
    The mentioned users who are actual members of the task's team, minus the comment's own
    author. A mention of someone not on the team -- a typo, or someone who has left -- simply
    resolves to nothing: there is no error, the same forgiving behaviour real products use.
    """
    usernames = extract_mentioned_usernames(content)
    if not usernames:
        return []
    users = User.query.filter(User.username.in_(usernames), User.team_id == team_id, User.is_active.is_(True)).all()
    return [u for u in users if u.id != exclude_user_id]
