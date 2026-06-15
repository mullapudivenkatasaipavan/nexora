import os, io, sqlite3
from datetime import datetime
from flask import Flask, render_template, redirect, url_for, request, flash, abort, send_file
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from flask_socketio import SocketIO, join_room, leave_room
from werkzeug.utils import secure_filename
from models import db, User, Group, GroupMembership, File, Message
from config import Config, allowed_file
from crypto_utils import encrypt_text, decrypt_text, encrypt_bytes, decrypt_bytes

# ---------- DB auto-migration for legacy SQLite ----------
def auto_migrate_sqlite(db_path):
    if not db_path.startswith("sqlite:///"):
        return

    path = db_path.replace("sqlite:///", "")

    try:
        conn = sqlite3.connect(path)
        cur = conn.cursor()

        # -----------------------------
        # USERS TABLE
        # -----------------------------
        cur.execute("PRAGMA table_info(users)")
        ucols = [r[1] for r in cur.fetchall()]

        if "status" not in ucols:
            cur.execute("""
                ALTER TABLE users ADD COLUMN status VARCHAR(20)
                NOT NULL DEFAULT 'approved'
            """)

        if "contact" not in ucols:
            cur.execute("ALTER TABLE users ADD COLUMN contact VARCHAR(100)")

        if "location" not in ucols:
            cur.execute("ALTER TABLE users ADD COLUMN location VARCHAR(255)")

        if "profile_image" not in ucols:
            cur.execute("ALTER TABLE users ADD COLUMN profile_image VARCHAR(255)")

        # password change request → TEXT type (stores pending/approved/rejected)
        if "pwd_change_request" not in ucols:
            cur.execute("ALTER TABLE users ADD COLUMN pwd_change_request TEXT")

        # private file upload permission (normal users)
        if "can_upload_private_files" not in ucols:
            cur.execute("""
                ALTER TABLE users ADD COLUMN can_upload_private_files
                BOOLEAN NOT NULL DEFAULT 0
            """)

        # -----------------------------
        # MESSAGES TABLE
        # -----------------------------
        cur.execute("PRAGMA table_info(messages)")
        mcols = [r[1] for r in cur.fetchall()]

        if "group_id" not in mcols:
            cur.execute("ALTER TABLE messages ADD COLUMN group_id INTEGER")

        if "file_id" not in mcols:
            cur.execute("ALTER TABLE messages ADD COLUMN file_id INTEGER")

        if "body_enc" not in mcols:
            cur.execute("ALTER TABLE messages ADD COLUMN body_enc TEXT")

        # unread tracking for notifications
        if "seen" not in mcols:
            cur.execute("""
                ALTER TABLE messages ADD COLUMN seen BOOLEAN NOT NULL DEFAULT 0
            """)

        conn.commit()

    except Exception as e:
        print("AUTO MIGRATION ERROR:", e)

    finally:
        try:
            conn.close()
        except:
            pass


# ---------- App factory ----------
def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)

    db.init_app(app)
    socketio = SocketIO(app, async_mode="eventlet", cors_allowed_origins='*')

    @app.context_processor
    def site_globals():
        return dict(
            show_back_button=True,
            back_url=url_for('index'),  # default = home page
            body_class="",
            body_style=""
        )
   
    
    @app.context_processor
    def inject_unread_counts():
        if not current_user.is_authenticated:
            return {}

        unread_total = 0
        unread_map = {}

        # 🟦 PRIVATE MESSAGE COUNT FOR CSP
        if current_user.role == 'csp':
            users_map = {u.id: u for u in User.query.filter(User.role=='user').all()}
            unread_map = {
                uid: Message.query.filter_by(sender_id=uid, receiver_id=current_user.id, seen=False).count()
                for uid in users_map.keys()
            }
            unread_total = sum(unread_map.values())
        else:
            users_map = {}

        # 🟧 GLOBAL NOTIFICATIONS FOR CSP (pending approvals)
        global_pending_count = 0
        if current_user.role == "csp":
            pending_users = User.query.filter_by(status="pending").count()
            pending_groups = Group.query.filter_by(status="pending").count()
            pending_memberships = GroupMembership.query.filter_by(status="pending").count()
            pending_files = File.query.filter_by(approved=False).count()
            pending_pwd = User.query.filter_by(pwd_change_request="pending").count()

            global_pending_count = (
                pending_users +
                pending_groups +
                pending_memberships +
                pending_files +
                pending_pwd
            )

        return dict(
            unread_map=unread_map,
            unread_total=unread_total,
            users_map=users_map,
            global_pending_count=global_pending_count
        )

    @app.context_processor
    def inject_unread_counts():
        try:
            if not current_user.is_authenticated:
                return {}
            if current_user.role == 'csp':
                users_map = {u.id: u for u in User.query.filter(User.role=='user').all()}
                # unread_map = {uid: Message.query.filter_by(sender_id=uid, receiver_id=current_user.id).count() for uid in users_map.keys()}
                unread_map = {
                    uid: Message.query.filter_by(
                        sender_id=uid,
                        receiver_id=current_user.id,
                        seen=False
                    ).count()
                    for uid in users_map.keys()
                }
                unread_total = sum(unread_map.values())
                return dict(unread_map=unread_map, unread_total=unread_total, users_map=users_map)
        except Exception:
            pass
        return {}

    login_manager = LoginManager(app)
    login_manager.login_view = "login"

    @login_manager.user_loader
    def load_user(user_id):
        return User.query.get(int(user_id))

    @app.context_processor
    def inject_globals():
        return dict(is_csp=(current_user.is_authenticated and current_user.role == "csp"))

    # init db & seed CSP
    with app.app_context():
        db.create_all()
        auto_migrate_sqlite(app.config["SQLALCHEMY_DATABASE_URI"])
        db.create_all()
        if not User.query.filter_by(role="csp").first():
            csp = User(email="csp@example.com", name="CSP Admin", role="csp", status="approved")
            csp.set_password("Csp@12345")
            db.session.add(csp)
            db.session.commit()

    # ---------- helpers ----------
    def require_csp():
        if not (current_user.is_authenticated and current_user.role == "csp"):
            abort(403)

    def private_room(a, b):
        a, b = int(a), int(b)
        if a > b:
            a, b = b, a
        return f"pm:{a}-{b}"

    # ---------- routes ----------
    @app.route("/")
    def index():
        if not current_user.is_authenticated:
            return render_template("index.html")
        if current_user.role == "user":
            approved_groups = Group.query.filter_by(status="approved").all()
            return render_template("dashboard.html", approved_groups=approved_groups)

        approved_groups = Group.query.filter_by(status="approved").all()
        my_memberships = GroupMembership.query.filter_by(user_id=current_user.id, status="approved").all()
        my_group_ids = {m.group_id for m in my_memberships}
        return render_template("dashboard.html", approved_groups=approved_groups, my_group_ids=my_group_ids)

    @app.route("/browse-groups")
    @login_required
    def browse_groups():
        # Only normal users should view this
        if current_user.role != "user":
            return redirect(url_for("index"))

        # Get groups the user has joined
        memberships = GroupMembership.query.filter_by(
            user_id=current_user.id, status="approved"
        ).all()

        joined_ids = {m.group_id for m in memberships}

        # Fetch all approved groups that user has NOT joined
        groups = Group.query.filter(
            Group.status == "approved",
            Group.id.not_in(joined_ids)
        ).all()

        # return render_template("browse_groups.html", groups=groups, joined_ids=joined_ids)
        return render_template(
            "browse_groups.html",
            groups=groups,
            joined_ids=joined_ids,
            back_url=url_for("index")   # <— home page
        )
    @app.route("/notifications")
    @login_required
    def notifications():

        # NORMAL USER NOTIFICATIONS (Unread private messages)
        if current_user.role == "user":
            unseen = Message.query.filter_by(receiver_id=current_user.id, seen=False).all()

            # Mark as seen
            for msg in unseen:
                msg.seen = True

            if unseen:
                db.session.commit()

            return render_template("notifications.html", messages=unseen)


        # CSP ADMIN NOTIFICATIONS (pending approvals)
        items = []

        # User approvals
        for u in User.query.filter_by(status="pending").all():
            items.append({
                "message": f"User '{u.name}' registration is pending approval.",
                "link": url_for('csp_users')
            })

        # Password reset
        for u in User.query.filter_by(pwd_change_request="pending").all():
            items.append({
                "message": f"Password change requested by {u.name}.",
                "link": url_for('csp_users')
            })

        # Pending groups
        for g in Group.query.filter_by(status="pending").all():
            items.append({
                "message": f"Group '{g.name}' awaiting approval.",
                "link": url_for('csp_home')
            })

        # Pending group join requests
        for m in GroupMembership.query.filter_by(status="pending").all():
            items.append({
                "message": f"{m.user.name} requested to join {m.group.name}.",
                "link": url_for('csp_home')
            })

        # Pending files
        for f in File.query.filter_by(approved=False).all():
            items.append({
                "message": f"File '{f.original_name}' awaiting approval.",
                "link": url_for('csp_home')
            })

        return render_template("notifications.html", items=items)


    # --- auth ---
    @app.route("/register", methods=["GET", "POST"])
    def register():
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            if not name or not email or not password:
                flash("All fields are required.", "danger")
                return redirect(url_for("register"))
            if User.query.filter_by(email=email).first():
                flash("Email already registered.", "danger")
                return redirect(url_for("register"))
            user = User(name=name, email=email, role="user", status="pending")
            user.set_password(password)
            db.session.add(user)
            db.session.commit()
            flash("Registered. Await CSP approval to log in.", "info")
            return redirect(url_for("login"))
        return render_template("register.html")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            user = User.query.filter_by(email=email).first()
            if not user or not user.check_password(password):
                flash("Invalid credentials.", "danger")
                return render_template("login.html")
            if user.status != "approved":
                flash("Your account is pending CSP approval.", "warning")
            login_user(user)

            # ⭐ Redirect Normal Users to /my-groups
            if user.role == "user":
                return redirect(url_for("my_groups"))

            # CSP Admin → Dashboard
            return redirect(url_for("index"))
        return render_template("login.html")

    @app.route("/logout")
    @login_required
    def logout():
        logout_user()
        return redirect(url_for("index"))

    # --- CSP: users ---
    @app.route("/csp/users")
    @login_required
    def csp_users():
        require_csp()
        users = User.query.order_by(User.created_at.desc()).all()
        return render_template("csp_users.html", users=users)
#    @app.route("/csp/file-logs/<int:file_id>")
 #   @login_required
 #   def file_logs(file_id):
  #      if current_user.role != "csp":
   #         abort(403)

#        logs = FileActivityLog.query.filter_by(file_id=file_id)\
 #                                   .order_by(FileActivityLog.timestamp.desc())\
  #                                  .all()

   #     f = File.query.get_or_404(file_id)

    #    return render_template("file_logs.html", logs=logs, file=f)


    @app.route("/csp/users/create", methods=["GET", "POST"])
    @login_required
    def csp_user_create():
        require_csp()
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            role = request.form.get("role", "user")
            if not name or not email or not password:
                flash("All fields are required.", "danger")
                return redirect(url_for("csp_user_create"))
            if User.query.filter_by(email=email).first():
                flash("Email already exists.", "danger")
                return redirect(url_for("csp_user_create"))
            u = User(name=name, email=email, role=role, status="approved")
            u.set_password(password)
            db.session.add(u)
            db.session.commit()
            flash("User created and approved.", "success")
            return redirect(url_for("csp_users"))
        return render_template("csp_user_create.html")
        # Edit user (CSP only)
    @app.route("/csp/users/<int:user_id>/edit", methods=["GET", "POST"])
    @login_required
    def csp_user_edit(user_id):
        require_csp()
        user = User.query.get_or_404(user_id)
        if user.role == "csp":
            flash("CSP admin cannot be edited.", "danger")
            return redirect(url_for("csp_users"))
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "").strip()
            role = request.form.get("role", "user")

            if not name or not email:
                flash("Name and email are required.", "danger")
                return redirect(url_for("csp_user_edit", user_id=user.id))

            if User.query.filter(User.email == email, User.id != user.id).first():
                flash("Email already in use by another account.", "danger")
                return redirect(url_for("csp_user_edit", user_id=user.id))

            user.name = name
            user.email = email
            user.role = role

            if password:
                user.set_password(password)
            user.can_upload_private_files = bool(request.form.get("can_upload_private_files"))
            db.session.commit()
            flash("User details updated successfully.", "success")
            return redirect(url_for("csp_users"))

        return render_template("csp_user_edit.html", user=user)

    # Delete user (CSP only)
    @app.post("/csp/users/<int:user_id>/delete")
    @login_required
    def csp_user_delete(user_id):
        require_csp()
        user = User.query.get_or_404(user_id)
        if user.role == "csp":
            flash("You cannot delete the CSP admin.", "danger")
            return redirect(url_for("csp_users"))

        # remove associated memberships and messages
        GroupMembership.query.filter_by(user_id=user.id).delete()
        Message.query.filter((Message.sender_id == user.id) | (Message.receiver_id == user.id)).delete()

        db.session.delete(user)
        db.session.commit()
        flash("User deleted successfully.", "success")
        return redirect(url_for("csp_users"))

    @app.post("/csp/users/<int:user_id>/<action>")
    @login_required
    def csp_user_action(user_id, action):
        require_csp()
        u = User.query.get_or_404(user_id)
        if action not in ("approve", "reject"):
            abort(400)
        u.status = "approved" if action == "approve" else "rejected"
        db.session.commit()
        socketio.emit("approval_update", {"type": "user", "user_id": u.id, "status": u.status}, room=f"user:{u.id}")
        flash(f"User {action}ed.", "success")
        return redirect(url_for("csp_users"))

    # --- CSP: groups (create + manage members) ---
    @app.route("/csp/groups/create", methods=["GET", "POST"])
    @login_required
    def csp_group_create():
        require_csp()
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            description = request.form.get("description", "").strip()
            member_ids = request.form.getlist("members")
            if not name:
                flash("Group name required.", "danger")
                return redirect(url_for("csp_group_create"))
            if Group.query.filter_by(name=name).first():
                flash("Group name already exists.", "danger")
                return redirect(url_for("csp_group_create"))
            g = Group(name=name, description=description, created_by=current_user.id,
                      status="approved", approved_by=current_user.id)
            db.session.add(g)
            db.session.commit()
            for mid in member_ids:
                try:
                    mid_i = int(mid)
                    if not GroupMembership.query.filter_by(user_id=mid_i, group_id=g.id).first():
                        db.session.add(GroupMembership(user_id=mid_i, group_id=g.id, status="approved"))
                except:
                    pass
            db.session.commit()
            flash("Group created and members added.", "success")
            return redirect(url_for("csp_groups_manage", group_id=g.id))
        users = User.query.filter(User.role == "user", User.status == "approved").all()
        return render_template("csp_group_create.html", users=users)
    @app.route("/csp/groups")
    @login_required
    def csp_groups_list():
        require_csp()
        groups = Group.query.order_by(Group.created_at.desc()).all()
        users = {u.id: u for u in User.query.filter(User.id.isnot(None)).all() if u is not None}
        return render_template("csp_groups_list.html", groups=groups, users=users)
    @app.route("/csp/groups/<int:group_id>/members", methods=["GET", "POST"])
    @login_required
    def csp_groups_manage(group_id):
        require_csp()
        g = Group.query.get_or_404(group_id)
        if request.method == "POST":
            selected = set(int(x) for x in request.form.getlist("members"))
            current = set(m.user_id for m in GroupMembership.query.filter_by(group_id=group_id, status="approved").all())
            for uid in selected - current:
                db.session.add(GroupMembership(user_id=uid, group_id=group_id, status="approved"))
                socketio.emit("approval_update", {"type": "membership", "group_id": group_id, "user_id": uid, "status": "approved"}, room=f"user:{uid}")
            for uid in current - selected:
                mem = GroupMembership.query.filter_by(user_id=uid, group_id=group_id, status="approved").first()
                if mem:
                    db.session.delete(mem)
            db.session.commit()
            flash("Members updated.", "success")
            return redirect(url_for("csp_groups_manage", group_id=group_id))
        all_users = User.query.filter(User.status == "approved").all()
        member_ids = {m.user_id for m in GroupMembership.query.filter_by(group_id=group_id, status="approved").all()}
        return render_template("csp_group_members.html", group=g, all_users=all_users, member_ids=member_ids)

    # --- NEW: CSP group view / edit / delete / remove member ---
    @app.route("/csp/groups/<int:group_id>/view")
    @login_required
    def csp_group_view(group_id):
        require_csp()
        group = Group.query.get_or_404(group_id)
        members = GroupMembership.query.filter_by(group_id=group.id, status="approved").all()
        users = {u.id: u for u in User.query.filter(User.id.isnot(None)).all() if u is not None}
        return render_template("csp_group_view.html", group=group, members=members, users=users)

    @app.route("/csp/groups/<int:group_id>/edit", methods=["GET", "POST"])
    @login_required
    def csp_group_edit(group_id):
        require_csp()
        group = Group.query.get_or_404(group_id)
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            description = request.form.get("description", "").strip()
            if not name:
                flash("Group name is required.", "danger")
                return redirect(url_for("csp_group_edit", group_id=group_id))
            if Group.query.filter(Group.name == name, Group.id != group.id).first():
                flash("Another group already uses this name.", "danger")
                return redirect(url_for("csp_group_edit", group_id=group_id))
            group.name = name
            group.description = description
            db.session.commit()
            flash("Group details updated.", "success")
            return redirect(url_for("csp_group_view", group_id=group.id))
        return render_template("csp_group_edit.html", group=group)

    @app.post("/csp/groups/<int:group_id>/delete")
    @login_required
    def csp_group_delete(group_id):
        require_csp()
        group = Group.query.get_or_404(group_id)

        # delete encrypted files from disk first
        files = File.query.filter_by(group_id=group.id).all()
        for f in files:
            try:
                os.remove(os.path.join(Config.UPLOAD_FOLDER, f.stored_name))
            except OSError:
                pass

        # cascade delete related rows
        GroupMembership.query.filter_by(group_id=group.id).delete()
        Message.query.filter_by(group_id=group.id).delete()
        File.query.filter_by(group_id=group.id).delete()
        db.session.delete(group)
        db.session.commit()

        flash("Group deleted successfully.", "success")
        return redirect(url_for("csp_home"))

    @app.post("/csp/groups/<int:group_id>/member/<int:user_id>/delete")
    @login_required
    def csp_member_delete(group_id, user_id):
        require_csp()
        membership = GroupMembership.query.filter_by(group_id=group_id, user_id=user_id).first()
        if membership:
            db.session.delete(membership)
            db.session.commit()
            flash("Member removed from group.", "success")
        return redirect(url_for("csp_group_view", group_id=group_id))

    # --- group detail / join ---
    @app.route("/groups/<int:group_id>")
    @login_required
    def group_detail(group_id):
        g = Group.query.get_or_404(group_id)

        membership = GroupMembership.query.filter_by(
            user_id=current_user.id,
            group_id=group_id
        ).first()

        # Is approved member?
        is_member = (
            current_user.role == "csp" or
            (membership and membership.status == "approved")
        )

        if not is_member:
            # show public view (join/pending/rejected logic)
            return render_template(
                "group_detail.html",
                group=g,
                is_member=False,
                membership=membership
            )

        # If member → show full file + member list
        files = File.query.filter_by(group_id=group_id).order_by(File.uploaded_at.desc()).all()
        members = GroupMembership.query.filter_by(group_id=group_id, status="approved").all()
        users = {u.id: u for u in User.query.filter(User.id.isnot(None)).all() if u is not None}

        return render_template(
            "group_detail.html",
            group=g,
            is_member=True,
            membership=membership,
            files=files,
            members=members,
            users=users,
            back_url=url_for("index")    # <— BACK TO HOME
        )


    @app.route("/my-groups")
    @login_required
    def my_groups():
        # Normal users only (CSP can access if you want)
        if current_user.role != "user":
            return redirect(url_for("index"))

        # Get approved memberships
        memberships = GroupMembership.query.filter_by(
            user_id=current_user.id, 
            status="approved"
        ).all()

        my_group_ids = [m.group_id for m in memberships]

        if not my_group_ids:
            # No groups joined
            return render_template("my_groups.html", groups=None)

        # Fetch the groups
        groups = Group.query.filter(
            Group.id.in_(my_group_ids),
            Group.status == "approved"
        ).all()

        # return render_template("my_groups.html", groups=groups)
        return render_template(
            "my_groups.html",
            groups=groups,
            show_back_button=False,
            back_url=url_for("index")
        )
    
    
    @app.route("/my-group-requests")
    @login_required
    def my_group_requests():
        if current_user.role != "user":
            return redirect(url_for("index"))

        my_groups = Group.query.filter_by(created_by=current_user.id).all()

        # return render_template("my_group_requests.html", groups=my_groups)
        return render_template(
            "my_group_requests.html",
            groups=my_groups,
            back_url=url_for("index")
        )



    @app.route("/groups/<int:group_id>/join", methods=["POST"])
    @login_required
    def request_join(group_id):
        g = Group.query.get_or_404(group_id)
        if g.status != "approved":
            abort(403)

        # Check if user already has a membership record
        existing = GroupMembership.query.filter_by(
            user_id=current_user.id,
            group_id=group_id
        ).first()

        # Case 1 → Already approved
        if existing and existing.status == "approved":
            flash("You are already a member of this group.", "info")
            return redirect(url_for("group_detail", group_id=group_id))

        # Case 2 → Pending
        if existing and existing.status == "pending":
            flash("Your previous request is still pending.", "warning")
            return redirect(url_for("group_detail", group_id=group_id))

        # Case 3 → Rejected → allow RE-REQUEST
        if existing and existing.status == "rejected":
            existing.status = "pending"
            db.session.commit()

            socketio.emit(
                "approval_update",
                {
                    "type": "membership",
                    "group_id": group_id,
                    "user_id": current_user.id,
                    "status": "pending"
                },
                room=f"user:{current_user.id}"
            )

            flash("Your request has been sent again.", "success")
            return redirect(url_for("group_detail", group_id=group_id))

        # Case 4 → No record exists → create new request
        if not existing:
            m = GroupMembership(
                user_id=current_user.id,
                group_id=group_id,
                status="pending"
            )
            db.session.add(m)
            db.session.commit()

            socketio.emit(
                "approval_update",
                {
                    "type": "membership",
                    "group_id": group_id,
                    "user_id": current_user.id,
                    "status": "pending"
                },
                room=f"user:{current_user.id}"
            )

            flash("Join request sent. Awaiting CSP approval.", "info")
            return redirect(url_for("group_detail", group_id=group_id))
        


    # --- group chat ---
    @app.route("/groups/<int:group_id>/chat", methods=["GET", "POST"])
    @login_required
    def group_chat(group_id):
        g = Group.query.get_or_404(group_id)
        if g.status != "approved" and current_user.role != "csp":
            # abort(403)
            return render_template("group_no_access.html", group=g)
        is_member = current_user.role == "csp" or GroupMembership.query.filter_by(
            user_id=current_user.id, group_id=group_id, status="approved"
        ).first() is not None
        if not is_member:
            return render_template("group_no_access.html", group=g)

        if request.method == "POST":
            body = request.form.get("body", "").strip()
            f = request.files.get("file")
            file_row = None
            if f and f.filename:
                if not allowed_file(f.filename):
                    flash("File type not allowed.", "danger")
                    return redirect(url_for("group_chat", group_id=group_id))
                filename = secure_filename(f"{datetime.utcnow().timestamp()}_{f.filename}.enc")
                enc = encrypt_bytes(f.read())
                with open(os.path.join(Config.UPLOAD_FOLDER, filename), "wb") as out:
                    out.write(enc)
                file_row = File(group_id=group_id, uploader_id=current_user.id,
                                original_name=f.filename, stored_name=filename, approved=False)
                db.session.add(file_row)
                db.session.commit()
            if not body and not file_row:
                flash("Message or file required.", "danger")
                return redirect(url_for("group_chat", group_id=group_id))

            msg = Message(
                sender_id=current_user.id,
                receiver_id=None,
                group_id=group_id,
                file_id=(file_row.id if file_row else None),
                body_enc=(encrypt_text(body) if body else None),
            )
            db.session.add(msg)
            db.session.commit()

            socketio.emit("new_message", {"scope": "group", "group_id": group_id}, room=f"group:{group_id}")
            flash("Posted to group chat. Files require CSP approval.", "info")
            return redirect(url_for("group_chat", group_id=group_id))

        users = {u.id: u for u in User.query.filter(User.id.isnot(None)).all() if u is not None}
        msgs = Message.query.filter_by(group_id=group_id).order_by(Message.created_at.asc()).all()
        for m in msgs:
            m.body = decrypt_text(m.body_enc) if m.body_enc else None
        # return render_template("group_chat.html", group=g, msgs=msgs, users=users)
        # Mark group messages seen
        unseen = Message.query.filter(
            Message.group_id == group_id,
            Message.sender_id != current_user.id,
            Message.seen == False
        ).all()

        for msg in unseen:
            msg.seen = True

        if unseen:
            db.session.commit()
        return render_template(
            "group_chat.html",
            group=g,
            msgs=msgs,
            users=users,
            back_url=url_for("group_detail", group_id=group_id)  # <— BACK GOES TO GROUP DETAIL
        )


    # --- files (encrypted at rest) ---
    def _can_view_file(file_row: File) -> bool:
        if not file_row.approved:
            return current_user.is_authenticated and (current_user.role == "csp" or current_user.id == file_row.uploader_id)
        if file_row.group_id:
            if current_user.role == "csp":
                return True
            return GroupMembership.query.filter_by(user_id=current_user.id, group_id=file_row.group_id, status="approved").first() is not None
        return current_user.is_authenticated

    # @app.route("/files/<int:file_id>/view")
    # @login_required
    # def view_file(file_id):
    #     frow = File.query.get_or_404(file_id)
    #     if not _can_view_file(frow):
    #         abort(403)
    #     enc_path = os.path.join(Config.UPLOAD_FOLDER, frow.stored_name)
    #     with open(enc_path, "rb") as fp:
    #         data = fp.read()
    #     plain = decrypt_bytes(data)
    #     return send_file(io.BytesIO(plain), download_name=frow.original_name, as_attachment=False)
    @app.route("/files/<int:file_id>/view")
    @login_required
    def view_file(file_id):
        frow = File.query.get_or_404(file_id)
        if not _can_view_file(frow):
            abort(403)

        enc_path = os.path.join(Config.UPLOAD_FOLDER, frow.stored_name)
        with open(enc_path, "rb") as fp:
            data = fp.read()
        plain = decrypt_bytes(data)
        return send_file(io.BytesIO(plain), download_name=frow.original_name, as_attachment=False)


    # @app.route("/files/<int:file_id>/download")
    # @login_required
    # def download_file(file_id):
    #     frow = File.query.get_or_404(file_id)
    #     if not _can_view_file(frow):
    #         abort(403)
    #     enc_path = os.path.join(Config.UPLOAD_FOLDER, frow.stored_name)
    #     with open(enc_path, "rb") as fp:
    #         data = fp.read()
    #     plain = decrypt_bytes(data)
    #     return send_file(io.BytesIO(plain), download_name=frow.original_name, as_attachment=True)
    @app.route("/files/<int:file_id>/download")
    @login_required
    def download_file(file_id):
        frow = File.query.get_or_404(file_id)
        if not _can_view_file(frow):
            abort(403)

        enc_path = os.path.join(Config.UPLOAD_FOLDER, frow.stored_name)
        with open(enc_path, "rb") as fp:
            data = fp.read()
        plain = decrypt_bytes(data)
        return send_file(io.BytesIO(plain), download_name=frow.original_name, as_attachment=True)


    @app.post("/files/<int:file_id>/delete")
    @login_required
    def delete_file(file_id):
        frow = File.query.get_or_404(file_id)
        if not (current_user.role == "csp" or (current_user.id == frow.uploader_id and not frow.approved)):
            abort(403)
        try:
            os.remove(os.path.join(Config.UPLOAD_FOLDER, frow.stored_name))
        except OSError:
            pass
        for m in Message.query.filter_by(file_id=frow.id).all():
            m.file_id = None
        db.session.delete(frow)
        db.session.commit()
        flash("File deleted.", "success")
        return redirect(request.referrer or url_for("index"))

    @app.route("/groups/<int:group_id>/upload", methods=["POST"])
    @login_required
    def upload_file(group_id):
        g = Group.query.get_or_404(group_id)
        is_member = current_user.role == "csp" or GroupMembership.query.filter_by(
            user_id=current_user.id, group_id=group_id, status="approved"
        ).first()
        if not is_member:
            abort(403)
        f = request.files.get("file")
        if not f or f.filename == "":
            flash("No file selected.", "danger")
            return redirect(url_for("group_detail", group_id=group_id))
        if not allowed_file(f.filename):
            flash("File type not allowed.", "danger")
            return redirect(url_for("group_detail", group_id=group_id))
        filename = secure_filename(f"{datetime.utcnow().timestamp()}_{f.filename}.enc")
        enc = encrypt_bytes(f.read())
        with open(os.path.join(Config.UPLOAD_FOLDER, filename), "wb") as out:
            out.write(enc)
        file_row = File(group_id=group_id, uploader_id=current_user.id,
                        original_name=f.filename, stored_name=filename, approved=False)
        db.session.add(file_row)
        db.session.commit()
        flash("File uploaded. Awaiting CSP approval.", "info")
        return redirect(url_for("group_detail", group_id=group_id))

    # --- CSP moderation dashboard & approvals ---
    @app.route("/csp")
    @login_required
    def csp_home():
        require_csp()

        # --- Pending ---
        pending_groups = Group.query.filter_by(status="pending").all()
        pending_memberships = GroupMembership.query.filter_by(status="pending").all()
        pending_files = File.query.filter_by(approved=False).all()
        pending_users = User.query.filter_by(status="pending").all()

        # --- Approved ---
        approved_groups = Group.query.filter_by(status="approved").all()
        approved_users = User.query.filter_by(status="approved").all()

        # --- Stats dictionary (all keys defined to prevent UndefinedError) ---
        stats = {
            "total_users": User.query.count(),
            "approved_users": len(approved_users),
            "total_groups": Group.query.count(),
            "approved_groups": len(approved_groups),
            "pending_groups": len(pending_groups),
            "pending_memberships": len(pending_memberships),
            "pending_files": len(pending_files),
            "pending_users": len(pending_users),
        }

        users = {u.id: u for u in User.query.filter(User.id.isnot(None)).all() if u is not None}
        groups = {g.id: g for g in Group.query.all()}

        return render_template(
            "csp_dashboard.html",
            stats=stats,
            pending_groups=pending_groups,
            pending_memberships=pending_memberships,
            pending_files=pending_files,
            pending_users=pending_users,
            approved_groups=approved_groups,
            users=users,
            groups=groups,
        )

        users = {u.id: u for u in User.query.filter(User.id.isnot(None)).all() if u is not None}
        groups = {g.id: g for g in Group.query.all()}
        return render_template(
            "csp_dashboard.html",
            pending_groups=pending_groups,
            pending_memberships=pending_memberships,
            pending_files=pending_files,
            pending_users=pending_users,
            stats=stats,
            users=users,
            groups=groups,
        )

    @app.post("/csp/group/<int:group_id>/<action>")
    @login_required
    def csp_group_action(group_id, action):
        require_csp()
        g = Group.query.get_or_404(group_id)

        if action not in ("approve", "reject"):
            abort(400)

        g.status = "approved" if action == "approve" else "rejected"
        g.approved_by = current_user.id if action == "approve" else None
        db.session.commit()

        # ⭐ NEW: Auto-add creator as approved member
        if action == "approve":
            existing = GroupMembership.query.filter_by(
                user_id=g.created_by,
                group_id=g.id
            ).first()

            if not existing:
                new_member = GroupMembership(
                    user_id=g.created_by,
                    group_id=g.id,
                    status="approved"
                )
                db.session.add(new_member)
                db.session.commit()

            # Notify the creator
            socketio.emit(
                "approval_update",
                {"type": "membership", "group_id": g.id, "user_id": g.created_by, "status": "approved"},
                room=f"user:{g.created_by}"
            )

        flash(f"Group {action}ed.", "success")
        return redirect(url_for("csp_home"))


    @app.post("/csp/membership/<int:membership_id>/<action>")
    @login_required
    def csp_membership_action(membership_id, action):
        require_csp()
        m = GroupMembership.query.get_or_404(membership_id)
        if action not in ("approve", "reject"):
            abort(400)
        m.status = "approved" if action == "approve" else "rejected"
        db.session.commit()
        socketio.emit("approval_update", {"type": "membership", "group_id": m.group_id, "user_id": m.user_id, "status": m.status}, room=f"user:{m.user_id}")
        flash(f"Membership {action}ed.", "success")
        return redirect(url_for("csp_home"))

    @app.post("/csp/file/<int:file_id>/<action>")
    @login_required
    def csp_file_action(file_id, action):
        require_csp()
        f = File.query.get_or_404(file_id)
        if action not in ("approve", "reject"):
            abort(400)
        if action == "approve":
            f.approved = True
            f.approved_by = current_user.id
            db.session.commit()
            socketio.emit("approval_update", {"type": "file", "file_id": f.id, "group_id": f.group_id, "status": "approved"}, room=f"user:{f.uploader_id}")
            if f.group_id:
                socketio.emit("approval_update", {"type": "file", "file_id": f.id, "group_id": f.group_id, "status": "approved"}, room=f"group:{f.group_id}")
        else:
            try:
                os.remove(os.path.join(Config.UPLOAD_FOLDER, f.stored_name))
            except OSError:
                pass
            for m in Message.query.filter_by(file_id=f.id).all():
                m.file_id = None
            db.session.delete(f)
            db.session.commit()
        flash(f"File {action}ed.", "success")
        return redirect(url_for("csp_home"))

    # --- private messages (CSP <-> user) ---
    @app.route("/messages", methods=["GET", "POST"])
    @login_required
    def messages():
        if current_user.role == "csp":
            uid = request.args.get("user_id", type=int)
            counterpart_id = uid
        else:
            csp = User.query.filter_by(role="csp").first()
            counterpart_id = csp.id if csp else None

        if request.method == "POST":
            body = request.form.get("body", "").strip()
            file_obj = request.files.get("file")
            file_row = None
            # Restrict private chat file uploads for normal users
            if file_obj and not (current_user.role == 'csp' or current_user.can_upload_private_files):
                flash("You do not have permission to upload files in private chat.", "danger")
                return redirect(url_for("messages", user_id=counterpart_id if current_user.role=='csp' else None))
            if file_obj and file_obj.filename:
                if not allowed_file(file_obj.filename):
                    flash("File type not allowed.", "danger")
                    return redirect(url_for("messages", user_id=counterpart_id if current_user.role == "csp" else None))
                filename = secure_filename(f"{datetime.utcnow().timestamp()}_{file_obj.filename}.enc")
                enc = encrypt_bytes(file_obj.read())
                with open(os.path.join(Config.UPLOAD_FOLDER, filename), "wb") as out:
                    out.write(enc)
                file_row = File(group_id=None, uploader_id=current_user.id,
                                original_name=file_obj.filename, stored_name=filename, approved=False)
                db.session.add(file_row)
                db.session.commit()
            if not body and not file_row:
                flash("Message or file required.", "danger")
                return redirect(url_for("messages", user_id=counterpart_id if current_user.role == "csp" else None))
            if counterpart_id is None:
                flash("No counterpart selected.", "danger")
                return redirect(url_for("messages"))

            msg = Message(
                sender_id=current_user.id,
                receiver_id=counterpart_id,
                group_id=None,
                file_id=(file_row.id if file_row else None),
                body_enc=(encrypt_text(body) if body else None),
            )
            db.session.add(msg)
            db.session.commit()

            # socketio.emit("new_message", {"scope": "private"}, room=private_room(current_user.id, counterpart_id))
            socketio.emit("new_message", {
                "scope": "private",
                "msg": {
                    "sender": current_user.name,
                    "is_me": True,
                    "timestamp": datetime.utcnow().strftime("%Y-%m-%d %H:%M"),
                    "body": body if body else "",
                    "file_html": (
                        f'<div class="mt-1">'
                        f'<a class="btn btn-sm btn-outline-secondary" href="/files/{file_row.id}/view" target="_blank">View</a>'
                        f'<a class="btn btn-sm btn-primary" href="/files/{file_row.id}/download">Download</a>'
                        f'</div>' if file_row else ""
                    )
                }
            }, room=private_room(current_user.id, counterpart_id))


            if file_row:
                flash("Message sent. File needs CSP approval to be visible to the other side.", "info")
            end                

            return redirect(url_for("messages", user_id=counterpart_id if current_user.role == "csp" else None))


        users = {u.id: u for u in User.query.filter(User.id.isnot(None)).all() if u is not None}
        thread = []
        if counterpart_id:
            thread = Message.query.filter(
                ((Message.sender_id == current_user.id) & (Message.receiver_id == counterpart_id)) |
                ((Message.sender_id == counterpart_id) & (Message.receiver_id == current_user.id))
            ).order_by(Message.created_at.asc()).all()
            # Mark messages as seen when CSP views conversation
            if current_user.role == "csp" and counterpart_id:
                unseen_msgs = Message.query.filter_by(
                    sender_id=counterpart_id,
                    receiver_id=current_user.id,
                    seen=False
                ).all()

                for msg in unseen_msgs:
                    msg.seen = True
                if unseen_msgs:
                    db.session.commit()
        for m in thread:
            m.body = decrypt_text(m.body_enc) if m.body_enc else None

        if counterpart_id:
            unseen = Message.query.filter_by(sender_id=counterpart_id, receiver_id=current_user.id, seen=False).all()
            for msg in unseen:
                msg.seen = True
            if unseen:
                db.session.commit()

        user_list = []
        if current_user.role == "csp":
            user_list = User.query.filter(User.role == "user", User.status == "approved").all()
        return render_template(
            "messages.html",
            thread=thread,
            users=users,
            counterpart_id=counterpart_id,
            user_list=user_list,
            back_url=url_for("index")   # <— SENDS BACK TO HOME
        )


    # @app.route("/profile", methods=["GET", "POST"])
    # @login_required
    # def profile():
    #     if request.method == "POST":
    #         name = request.form.get("name", "").strip()
    #         contact = request.form.get("contact", "").strip()
    #         location = request.form.get("location", "").strip()

    #         if name:
    #             current_user.name = name
    #         current_user.contact = contact
    #         current_user.location = location

    #         # -------- PROFILE IMAGE --------
    #         file_obj = request.files.get("profile_image")
    #         if file_obj and file_obj.filename:
    #             filename = secure_filename(file_obj.filename)
    #             dest = os.path.join(current_app.root_path, 'uploads', f"profile_{current_user.id}_{filename}")
    #             file_obj.save(dest)
    #             current_user.profile_image = os.path.basename(dest)

    #         # -------- NORMAL USER → REQUEST PASSWORD CHANGE --------
    #         if request.form.get("request_password_change"):
    #             current_user.pwd_change_request = "pending"
    #             flash("Password change request sent to CSP admin.", "info")

    #         # -------- CSP ADMIN DIRECT PASSWORD CHANGE --------
    #         if current_user.role == "csp" and request.form.get("change_password"):
    #             new_pwd = request.form.get("new_password", "").strip()
    #             if new_pwd:
    #                 current_user.set_password(new_pwd)
    #                 flash("Password changed successfully.", "success")
    #             else:
    #                 flash("Password cannot be empty.", "danger")

    #         # -------- NORMAL USER → CHANGE PASSWORD AFTER APPROVAL --------
    #         if (
    #             current_user.role == "user"
    #             and current_user.pwd_change_request == "approved"
    #             and request.form.get("change_password")
    #         ):
    #             new_pwd = request.form.get("new_password", "").strip()
    #             if new_pwd:
    #                 current_user.set_password(new_pwd)
    #                 current_user.pwd_change_request = None  # reset once used
    #                 flash("Password changed successfully.", "success")
    #             else:
    #                 flash("Password cannot be empty.", "danger")

    #         db.session.commit()
    #         return redirect(url_for('profile'))

    #     # return render_template('profile.html')
    #     return render_template('profile.html', back_url=url_for("index"))

    @app.route("/profile", methods=["GET", "POST"])
    @login_required
    def profile():
        if request.method == "POST":

            # BASIC INFO UPDATE
            name = request.form.get("name", "").strip()
            contact = request.form.get("contact", "").strip()
            location = request.form.get("location", "").strip()

            if name:
                current_user.name = name

            current_user.contact = contact
            current_user.location = location

            # IMAGE UPLOAD
            file_obj = request.files.get("profile_image")
            if file_obj and file_obj.filename:
                filename = secure_filename(file_obj.filename)

                # Ensure folder exists
                profile_dir = os.path.join("static", "profile")
                os.makedirs(profile_dir, exist_ok=True)

                save_path = os.path.join(profile_dir, f"profile_{current_user.id}_{filename}")
                file_obj.save(save_path)

                current_user.profile_image = f"profile_{current_user.id}_{filename}"

            # NORMAL USER REQUESTS PASSWORD CHANGE
            if current_user.role == "user":

                # Request password change (first time or again)
                if request.form.get("request_password_change"):
                    current_user.pwd_change_request = "pending"
                    flash("Password change request submitted to admin.", "info")

                # User changes password after approval
                if (
                    current_user.pwd_change_request == "approved"
                    and request.form.get("change_password")
                ):
                    new_pwd = request.form.get("new_password", "").strip()
                    if new_pwd:
                        current_user.set_password(new_pwd)
                        current_user.pwd_change_request = None
                        flash("Password changed successfully.", "success")
                    else:
                        flash("Password cannot be empty.", "danger")

            db.session.commit()
            return redirect(url_for("profile"))

        return render_template("profile.html")

    @app.post("/csp/password/<int:user_id>/<action>")
    @login_required
    def csp_password_action(user_id, action):
        require_csp()
        u = User.query.get_or_404(user_id)

        if action == "approve":
            u.pwd_change_request = "approved"
            flash(f"Password change approved for {u.name}", "success")

        elif action == "reject":
            u.pwd_change_request = "rejected"
            flash(f"Password change rejected for {u.name}", "danger")

        db.session.commit()
        return redirect(url_for("csp_home"))


    @app.route("/groups/create", methods=["GET", "POST"])
    @login_required
    def group_create():
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            description = request.form.get("description", "").strip()
            if not name:
                flash("Group name required.", "danger")
                return redirect(url_for("group_create"))
            if Group.query.filter_by(name=name).first():
                flash("Group name already exists.", "danger")
                return redirect(url_for("group_create"))
            g = Group(name=name, description=description, created_by=current_user.id, status='pending')
            db.session.add(g)
            db.session.commit()
            flash("Group request submitted for admin approval.", "success")
            return redirect(url_for('index'))
        # return render_template("group_create.html")
        return render_template("group_create.html", back_url=url_for("index"))
    
    @app.route('/groups/<int:group_id>/request-access', methods=["POST"])
    @login_required
    def request_group_access(group_id):
        # Check if already requested
        existing = GroupMembership.query.filter_by(
            user_id=current_user.id, 
            group_id=group_id
        ).first()

        if existing and existing.status == "pending":
            flash("You already requested access.", "info")
            return redirect(url_for("groups"))

        # Create new request
        new_req = GroupMembership(
            user_id=current_user.id,
            group_id=group_id,
            status="pending"
        )
        db.session.add(new_req)
        db.session.commit()

        flash("Request sent to group admin.", "success")
        return redirect(url_for("groups"))


    # --- Socket.IO events ---
    @socketio.on("join")
    def on_join(data):
        if not current_user.is_authenticated:
            return
        join_room(f"user:{current_user.id}")  # personal notifications
        kind = (data or {}).get("kind")
        if kind == "group":
            gid = int(data.get("group_id"))
            if current_user.role == "csp" or GroupMembership.query.filter_by(user_id=current_user.id, group_id=gid, status="approved").first():
                join_room(f"group:{gid}")
        elif kind == "private":
            other = int(data.get("user_id"))
            join_room(private_room(current_user.id, other))

    @socketio.on("leave")
    def on_leave(data):
        kind = (data or {}).get("kind")
        if kind == "group":
            leave_room(f"group:{int(data.get('group_id'))}")
        elif kind == "private":
            other = int(data.get("user_id"))
            leave_room(private_room(current_user.id, other))

    # expose socketio for run.py
    app.socketio = socketio
    return app

if __name__ == "__main__":
    app = create_app()
    app.socketio.run(app, host="127.0.0.1", port=5000, debug=True)
  
