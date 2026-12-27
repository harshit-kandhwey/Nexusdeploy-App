import secrets

import bcrypt
from flask import current_app

from ..extensions import db
from ..utils.validation import ERASED_EMAIL_DOMAIN
from .types import UTCDateTime, utcnow

# One throwaway hash per bcrypt cost, made on first use from a random password nobody knows.
_DUMMY_HASHES = {}


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(120), unique=True, nullable=False, index=True)
    username = db.Column(db.String(80), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    full_name = db.Column(db.String(200))
    # admin, manager, developer
    role = db.Column(db.String(20), default="developer")
    is_active = db.Column(db.Boolean, default=True)
    # Embedded in every JWT as the "tv" claim; bumping it revokes all of the
    # user's outstanding access and refresh tokens at once.
    token_version = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    # Set when the user proves they control the address (services/account_tokens.py).
    # Informational: login does not require it.
    email_verified_at = db.Column(UTCDateTime, nullable=True)
    created_at = db.Column(UTCDateTime, default=utcnow)
    updated_at = db.Column(UTCDateTime, default=utcnow, onupdate=utcnow)

    # Preferences control the email channel only; the in-app notification (see
    # models/notification.py) is always written regardless of these.
    notify_email_on_assignment = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())
    notify_email_on_comment = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())
    notify_email_on_due_soon = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())
    notify_email_on_overdue = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())
    notify_email_on_mention = db.Column(db.Boolean, nullable=False, default=True, server_default=db.true())

    # Relationships
    team_id = db.Column(db.Integer, db.ForeignKey("teams.id"))
    team = db.relationship("Team", back_populates="members")
    created_tasks = db.relationship("Task", back_populates="creator", foreign_keys="Task.creator_id")
    assigned_tasks = db.relationship("Task", back_populates="assignee", foreign_keys="Task.assignee_id")
    comments = db.relationship("Comment", back_populates="author", cascade="all, delete-orphan")
    watched_tasks = db.relationship("Task", secondary="task_watchers", back_populates="watchers")

    # Case-insensitive uniqueness, whatever wrote the row (the columns' own unique
    # constraints are case-sensitive). Migration e7a3b1c94d05 creates them.
    # The CHECKs (migration d8a1f3c5b7e2) keep the stored value lowercase, so the application's
    # lowercase-on-write (ADR 0003) cannot be bypassed by a direct write.
    __table_args__ = (
        db.Index("ix_users_username_lower", db.func.lower(username), unique=True),
        db.Index("ix_users_email_lower", db.func.lower(email), unique=True),
        db.CheckConstraint("username = lower(username)", name="ck_users_username_lowercase"),
        db.CheckConstraint("email = lower(email)", name="ck_users_email_lowercase"),
    )

    def set_password(self, password):
        """Hash and set password"""
        self.password_hash = bcrypt.hashpw(
            password.encode("utf-8"), bcrypt.gensalt(rounds=current_app.config["BCRYPT_ROUNDS"])
        ).decode("utf-8")

    @staticmethod
    def burn_password_check(password):
        """
        Do the work of a real password check against a throwaway hash, and return False.

        Login calls this for a username that does not exist. Without it that request
        returns in about a millisecond while a real user's takes a full bcrypt round,
        so the response time tells an attacker which usernames exist.
        """
        encoded = password.encode("utf-8")
        if len(encoded) > 72:  # check_password skips bcrypt for these too; keep the two alike
            return False
        bcrypt.checkpw(encoded, User.dummy_hash())
        return False

    @staticmethod
    def dummy_hash():
        rounds = current_app.config["BCRYPT_ROUNDS"]
        if rounds not in _DUMMY_HASHES:
            _DUMMY_HASHES[rounds] = bcrypt.hashpw(secrets.token_hex(16).encode(), bcrypt.gensalt(rounds=rounds))
        return _DUMMY_HASHES[rounds]

    @property
    def is_erased(self):
        """Personal data was removed (POST /users/{id}/erase), which leaves this placeholder address."""
        return self.email == f"erased-user-{self.id}@{ERASED_EMAIL_DOMAIN}"

    def check_password(self, password):
        """Verify password"""
        encoded = password.encode("utf-8")
        if len(encoded) > 72:
            # bcrypt raises on more than 72 bytes; no stored password is that long
            # (registration rejects it), so it cannot match.
            return False
        return bcrypt.checkpw(encoded, self.password_hash.encode("utf-8"))

    def to_public_dict(self):
        """What anyone who can read something this user wrote may see: who they are, nothing about them."""
        return {"id": self.id, "username": self.username, "full_name": self.full_name}

    def to_dict(self, include_email=False):
        data = {
            "id": self.id,
            "username": self.username,
            "full_name": self.full_name,
            "role": self.role,
            "is_active": self.is_active,
            "team_id": self.team_id,
            "created_at": self.created_at.isoformat(),
            "email_verified": self.email_verified_at is not None,
            "notify_email_on_assignment": self.notify_email_on_assignment,
            "notify_email_on_comment": self.notify_email_on_comment,
            "notify_email_on_due_soon": self.notify_email_on_due_soon,
            "notify_email_on_overdue": self.notify_email_on_overdue,
            "notify_email_on_mention": self.notify_email_on_mention,
        }
        if include_email:
            data["email"] = self.email
        return data

    def __repr__(self):
        return f"<User {self.username}>"
