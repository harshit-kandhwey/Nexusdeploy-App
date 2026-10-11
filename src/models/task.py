from ..extensions import db
from .preload import attachments_to_dicts, comments_to_dicts, counts_of_task
from .types import UTCDateTime, utcnow

# G4: who gets notified of a task's comments beyond the assignee. A pure join table (no
# extra columns), so no dedicated model class -- mirrors the plain-association-table pattern
# already used for many-to-many links in this codebase's migrations.
task_watchers = db.Table(
    "task_watchers",
    # ON DELETE CASCADE: a bulk delete of a task or user (no ORM cascade) clears its rows instead of failing.
    db.Column("task_id", db.Integer, db.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
    db.Column("user_id", db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
)


class Task(db.Model):
    __tablename__ = "tasks"

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text)
    # todo, in_progress, in_review, done
    status = db.Column(db.String(20), default="todo")
    # low, medium, high, critical
    priority = db.Column(db.String(20), default="medium")
    # Free-form short strings (G4), not a fixed vocabulary; see utils/validation.py's
    # validate_labels for the shape rules. default=list, not [], so every row does not
    # share one mutable list object.
    labels = db.Column(db.JSON, nullable=False, default=list)

    # Foreign keys
    project_id = db.Column(db.Integer, db.ForeignKey("projects.id"), nullable=False)
    creator_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    assignee_id = db.Column(db.Integer, db.ForeignKey("users.id"))
    # G4: single-level subtasks. A subtask's own parent_task_id must be NULL (see
    # api/v1/tasks.py's _check_parent_task) -- deeper nesting and cycles are out of scope.
    # ondelete=SET NULL: deleting a parent detaches its subtasks rather than deleting them too.
    parent_task_id = db.Column(db.Integer, db.ForeignKey("tasks.id", ondelete="SET NULL"), index=True)

    # Dates
    due_date = db.Column(UTCDateTime)
    created_at = db.Column(UTCDateTime, default=utcnow)
    updated_at = db.Column(UTCDateTime, default=utcnow, onupdate=utcnow)
    completed_at = db.Column(UTCDateTime)

    # Relationships
    project = db.relationship("Project", back_populates="tasks")
    creator = db.relationship("User", back_populates="created_tasks", foreign_keys=[creator_id])
    assignee = db.relationship("User", back_populates="assigned_tasks", foreign_keys=[assignee_id])
    comments = db.relationship("Comment", back_populates="task", cascade="all, delete-orphan")
    attachments = db.relationship("Attachment", back_populates="task", cascade="all, delete-orphan")
    watchers = db.relationship("User", secondary=task_watchers, back_populates="watched_tasks")
    parent_task = db.relationship("Task", remote_side=[id], back_populates="subtasks")
    subtasks = db.relationship("Task", back_populates="parent_task")
    time_entries = db.relationship("TimeEntry", back_populates="task", cascade="all, delete-orphan")

    def to_dict(self, include_comments=False):
        # Counted in the database (one grouped query per kind for a page: see preload.tasks_to_dicts), not by
        # loading every subtask, comment, attachment, watcher and time entry.
        counts = counts_of_task(self)
        data = {
            "id": self.id,
            "title": self.title,
            "description": self.description,
            "status": self.status,
            "priority": self.priority,
            "labels": self.labels or [],
            "project_id": self.project_id,
            "project_name": self.project.name if self.project else None,
            "parent_task_id": self.parent_task_id,
            "subtask_count": counts["subtask_count"],
            "creator": self.creator.to_public_dict() if self.creator else None,
            "assignee": self.assignee.to_public_dict() if self.assignee else None,
            "due_date": self.due_date.isoformat() if self.due_date else None,
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "completed_at": (self.completed_at.isoformat() if self.completed_at else None),
            "comment_count": counts["comment_count"],
            "attachment_count": counts["attachment_count"],
            "watcher_count": counts["watcher_count"],
            "total_minutes": counts["total_minutes"],
        }

        if include_comments:
            data["comments"] = comments_to_dicts(self.comments)
            data["attachments"] = attachments_to_dicts(self.attachments)

        return data
