from datetime import datetime
from flask_sqlalchemy import SQLAlchemy
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash

db = SQLAlchemy()

class User(UserMixin, db.Model):
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False)
    name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), default="user", nullable=False)  # 'csp' or 'user'
    status = db.Column(db.String(20), default="approved", nullable=False)  # 'approved','pending','rejected'
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    contact = db.Column(db.String(100))
    location = db.Column(db.String(255))
    profile_image = db.Column(db.String(255))
    pwd_change_request = db.Column(db.Boolean, default=False, nullable=False)
    can_upload_private_files = db.Column(db.Boolean, default=False)
    group_memberships = db.relationship(
        "GroupMembership",
        back_populates="user"
    )

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class FileActivityLog(db.Model):
    __tablename__ = 'file_activity_log'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, nullable=False)
    group_id = db.Column(db.Integer, nullable=False)
    filename = db.Column(db.String(255), nullable=False)
    action = db.Column(db.String(50), nullable=False)  # upload / download
    timestamp = db.Column(db.DateTime, default=datetime.utcnow)


class Group(db.Model):
    __tablename__ = "groups"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)
    description = db.Column(db.Text, default="")
    created_by = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    status = db.Column(db.String(20), default="pending", nullable=False)
    approved_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    created_at = db.Column(db.DateTime, default=datetime.utcnow)

    # ✅ ALL MEMBERSHIPS (includes pending, approved, rejected)
    memberships = db.relationship(
        "GroupMembership",
        back_populates="group",
        lazy="dynamic",
        cascade="all, delete-orphan"
    )

    # ✅ ONLY APPROVED MEMBERSHIPS
    approved_memberships = db.relationship(
        "GroupMembership",
        primaryjoin="and_(GroupMembership.group_id==Group.id, GroupMembership.status=='approved')",
        viewonly=True,
        lazy="select"
    )

    # ✅ ONLY PENDING MEMBERSHIPS
    pending_memberships = db.relationship(
        "GroupMembership",
        primaryjoin="and_(GroupMembership.group_id==Group.id, GroupMembership.status=='pending')",
        viewonly=True
    )

class GroupMembership(db.Model):
    __tablename__ = "group_memberships"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    group_id = db.Column(db.Integer, db.ForeignKey("groups.id"), nullable=False)
    status = db.Column(db.String(20), default="pending", nullable=False)  # 'pending','approved','rejected'
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    user = db.relationship("User", back_populates="group_memberships", foreign_keys=[user_id])
    group = db.relationship("Group", back_populates="memberships", foreign_keys=[group_id])
    __table_args__ = (db.UniqueConstraint('user_id', 'group_id', name='uq_user_group'),)

class File(db.Model):
    __tablename__ = "files"
    id = db.Column(db.Integer, primary_key=True)
    group_id = db.Column(db.Integer, db.ForeignKey("groups.id"), nullable=True)
    uploader_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    original_name = db.Column(db.String(255), nullable=False)
    stored_name = db.Column(db.String(255), nullable=False)  # encrypted on disk
    approved = db.Column(db.Boolean, default=False, nullable=False)
    approved_by = db.Column(db.Integer, db.ForeignKey("users.id"))
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow)

class Message(db.Model):
    __tablename__ = "messages"
    id = db.Column(db.Integer, primary_key=True)
    sender_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    receiver_id = db.Column(db.Integer, db.ForeignKey("users.id"))  # null for group messages
    group_id = db.Column(db.Integer, db.ForeignKey("groups.id"))    # null for private messages
    file_id = db.Column(db.Integer, db.ForeignKey("files.id"))      # optional attachment
    body_enc = db.Column(db.Text, nullable=True)  # encrypted text
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    seen = db.Column(db.Boolean, default=False, nullable=False)
