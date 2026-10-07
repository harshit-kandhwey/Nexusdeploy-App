from ..extensions import db
from .preload import counts_of_team
from .types import UTCDateTime, utcnow


class Team(db.Model):
    __tablename__ = "teams"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, unique=True)
    description = db.Column(db.Text)
    # active, archived (G4). An archived team is otherwise unrestricted today: no route treats
    # it differently, the same as an archived project.
    status = db.Column(db.String(20), nullable=False, default="active")
    created_at = db.Column(UTCDateTime, default=utcnow)
    updated_at = db.Column(UTCDateTime, default=utcnow, onupdate=utcnow)

    # Relationships
    members = db.relationship("User", back_populates="team")
    projects = db.relationship("Project", back_populates="team", cascade="all, delete-orphan")

    # The column's own unique constraint is case-sensitive; this makes "Alpha" and "alpha" the same name,
    # whatever wrote the row. Migration d8a1f3c5b7e2 creates it.
    __table_args__ = (db.Index("ix_teams_name_lower", db.func.lower(name), unique=True),)

    def to_dict(self):
        counts = counts_of_team(self)
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "status": self.status,
            "member_count": counts["member_count"],
            "project_count": counts["project_count"],
            "created_at": self.created_at.isoformat(),
        }
