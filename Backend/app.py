from flask import Flask, request, jsonify, session, render_template, send_from_directory, abort, redirect
from werkzeug.security import generate_password_hash, check_password_hash
import os, re, html, json, urllib.request, urllib.error
import psycopg2
from psycopg2.extras import DictCursor
from werkzeug.utils import secure_filename
from uuid import uuid4

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE_URL = os.environ.get("DATABASE_URL") or os.environ.get("SUPABASE_DB_URL")
if not DATABASE_URL:
    raise RuntimeError("DATABASE_URL is not configured. Add your Supabase PostgreSQL connection string in Vercel Environment Variables.")

app = Flask(__name__, template_folder="../templates", static_folder="../static")
app.secret_key = os.environ.get("SECRET_KEY")
if not app.secret_key:
    raise RuntimeError("SECRET_KEY is not configured. Add a secure SECRET_KEY in Vercel Environment Variables.")
UPLOAD_DIR = os.environ.get("UPLOAD_DIR") or ("/tmp/learnloop-uploads" if os.environ.get("VERCEL") else os.path.join(BASE_DIR, "uploads"))
os.makedirs(UPLOAD_DIR, exist_ok=True)
ALLOWED_VIDEO_EXTENSIONS = {"mp4", "webm", "mov", "m4v"}
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024


SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_SERVICE_ROLE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
VIDEO_BUCKET = os.environ.get("SUPABASE_VIDEO_BUCKET", "file_uploads")
VIDEO_MAX_BYTES = 50 * 1024 * 1024


def storage_request(method, storage_path, payload=None):
    """Call Supabase Storage using the server-only service role key."""
    if not SUPABASE_URL or not SUPABASE_SERVICE_ROLE_KEY:
        raise RuntimeError("Video storage is not configured. Add SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY in Vercel.")
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        f"{SUPABASE_URL}/storage/v1{storage_path}",
        data=body,
        method=method,
        headers={
            "apikey": SUPABASE_SERVICE_ROLE_KEY,
            "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
            "Content-Type": "application/json"
        }
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            raw = response.read()
            return json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")[:500]
        app.logger.error("Supabase Storage request failed (%s): %s", error.code, detail)
        raise RuntimeError("Supabase Storage could not complete the request. Check the bucket and storage settings.")


def create_video_download_url(storage_path):
    result = storage_request("POST", f"/object/sign/{VIDEO_BUCKET}/{storage_path}", {"expiresIn": 3600})
    signed = result.get("signedURL") or result.get("signedUrl")
    if not signed:
        raise RuntimeError("Supabase did not return a signed video URL.")
    return signed if signed.startswith("http") else f"{SUPABASE_URL}/storage/v1{signed}"


class DatabaseConnection:
    """Small compatibility wrapper around PostgreSQL for LearnLoop queries."""
    def __init__(self):
        self.connection = psycopg2.connect(DATABASE_URL, cursor_factory=DictCursor, sslmode="require", connect_timeout=10)

    def execute(self, sql, params=None):
        cursor = self.connection.cursor()
        cursor.execute(sql.replace("?", "%s"), params or ())
        return cursor

    def executemany(self, sql, params):
        cursor = self.connection.cursor()
        cursor.executemany(sql.replace("?", "%s"), params)
        return cursor

    def commit(self):
        self.connection.commit()

    def close(self):
        self.connection.close()


def db():
    return DatabaseConnection()


def init_db():
    # All tables are created once in Supabase using Backend/schema.sql.
    conn = db()
    # Safe, idempotent migration for timestamped chapters on existing Supabase databases.
    conn.execute("ALTER TABLE exchange_videos ADD COLUMN IF NOT EXISTS chapters TEXT NOT NULL DEFAULT '[]'")
    conn.execute("ALTER TABLE exchange_video_views ADD COLUMN IF NOT EXISTS position_seconds DOUBLE PRECISION NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE exchange_video_views ADD COLUMN IF NOT EXISTS duration_seconds DOUBLE PRECISION NOT NULL DEFAULT 0")
    conn.execute("ALTER TABLE exchange_video_views ADD COLUMN IF NOT EXISTS updated_at TEXT DEFAULT CURRENT_TIMESTAMP::text")
    conn.execute("""CREATE TABLE IF NOT EXISTS exchange_video_views (
        video_id BIGINT NOT NULL REFERENCES exchange_videos(id) ON DELETE CASCADE,
        user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        completed_at TEXT DEFAULT CURRENT_TIMESTAMP::text,
        PRIMARY KEY (video_id, user_id)
    )""")
    count = conn.execute("SELECT COUNT(*) FROM skills WHERE kind='catalog'").fetchone()[0]
    if count == 0:
        skills = [
            ("Python","technology","Programming, automation and problem solving","Beginner"),
            ("Java","technology","Object-oriented programming and application development","Beginner"),
            ("Web Development","technology","HTML, CSS, JavaScript and modern web basics","Beginner"),
            ("React","technology","Build interactive web interfaces with React","Intermediate"),
            ("SQL","technology","Databases, queries and data management","Beginner"),
            ("Cybersecurity","technology","Security fundamentals and safe digital practices","Beginner"),
            ("UI/UX Design","design","User interface design, wireframes and user experience","Beginner"),
            ("Canva","design","Visual design, presentations and social graphics","Beginner"),
            ("Public Speaking","communication","Confidence, presentation and speaking skills","Beginner"),
            ("Content Writing","creative","Writing clear, useful and engaging content","Beginner"),
            ("Video Editing","creative","Edit videos, reels and short-form content","Beginner"),
            ("Photography","creative","Composition, lighting and mobile photography","Beginner"),
            ("Data Analytics","academic","Data cleaning, analysis and visualization","Beginner"),
            ("Machine Learning","academic","Machine learning concepts and practical models","Intermediate"),
            ("App Development","technology","Build mobile applications and interfaces","Beginner")
        ]
        conn.executemany(
            "INSERT INTO skills(name,category,description,level,kind) VALUES(?,?,?,?,?)",
            [(a,b,c,d,"catalog") for a,b,c,d in skills]
        )
    conn.commit()
    conn.close()


def configured_admin_emails():
    return {email.strip().lower() for email in os.environ.get("ADMIN_EMAILS", "").split(",") if email.strip()}


def is_admin_user(user):
    return bool(user and user["email"] and user["email"].strip().lower() in configured_admin_emails())


def current_user():
    uid = session.get("user_id")
    if not uid:
        return None
    conn = db()
    user = conn.execute("SELECT id,name,email FROM users WHERE id=?", (uid,)).fetchone()
    conn.close()
    return user

@app.route("/")
def home():
    return render_template("index.html")


@app.get("/admin")
def admin_panel():
    user = current_user()
    if not user:
        abort(401)
    if not is_admin_user(user):
        abort(403)
    return render_template("admin.html")


@app.get("/api/admin/overview")
def admin_overview():
    user = current_user()
    if not user:
        return jsonify(success=False, message="Please log in first."), 401
    if not is_admin_user(user):
        return jsonify(success=False, message="Administrator access is required."), 403

    conn = db()
    counts = {
        "users": conn.execute("SELECT COUNT(*) FROM users").fetchone()[0],
        "skills": conn.execute("SELECT COUNT(*) FROM skills").fetchone()[0],
        "exchanges": conn.execute("SELECT COUNT(*) FROM peer_exchanges").fetchone()[0],
        "videos": conn.execute("SELECT COUNT(*) FROM exchange_videos").fetchone()[0],
        "certificates": conn.execute("SELECT COUNT(*) FROM certificates").fetchone()[0],
        "lesson_completions": conn.execute("SELECT COUNT(*) FROM lesson_completions").fetchone()[0]
    }
    recent_users = conn.execute("SELECT id,name,email,created_at FROM users ORDER BY id DESC LIMIT 8").fetchall()
    recent_exchanges = conn.execute("""SELECT e.id,e.status,e.created_at,a.name AS requester_name,b.name AS peer_name
        FROM peer_exchanges e JOIN users a ON a.id=e.requester_id JOIN users b ON b.id=e.peer_id
        ORDER BY e.id DESC LIMIT 8""").fetchall()
    recent_videos = conn.execute("""SELECT v.id,v.exchange_id,v.title,v.skill,v.original_name,v.created_at,u.name AS uploader_name
        FROM exchange_videos v JOIN users u ON u.id=v.uploader_id ORDER BY v.id DESC LIMIT 8""").fetchall()
    conn.close()
    return jsonify(success=True, counts=counts,
        recent_users=[dict(row) for row in recent_users],
        recent_exchanges=[dict(row) for row in recent_exchanges],
        recent_videos=[dict(row) for row in recent_videos])


@app.get("/api/admin/health")
def admin_health():
    user = current_user()
    if not user:
        return jsonify(success=False, message="Please log in first."), 401
    if not is_admin_user(user):
        return jsonify(success=False, message="Administrator access is required."), 403

    checks = []
    try:
        conn = db()
        conn.execute("SELECT 1").fetchone()
        conn.close()
        checks.append({"name": "Supabase database connection", "status": "pass", "detail": "Database query completed successfully."})
    except Exception as exc:
        app.logger.exception("Admin health check: database connection failed")
        checks.append({"name": "Supabase database connection", "status": "fail", "detail": "Database connection failed. Check Vercel database settings."})
    try:
        probe_path = os.path.join(UPLOAD_DIR, ".learnloop-health-check")
        with open(probe_path, "w", encoding="utf-8") as probe:
            probe.write("ok")
        os.remove(probe_path)
        detail = "Upload directory is writable for this running instance."
        if os.environ.get("VERCEL"):
            detail += " Note: Vercel local files are temporary; use persistent object storage for production videos."
        checks.append({"name": "Video upload directory", "status": "pass", "detail": detail})
    except Exception:
        app.logger.exception("Admin health check: upload directory failed")
        checks.append({"name": "Video upload directory", "status": "fail", "detail": "The configured upload directory is not writable."})
    checks.append({"name": "Admin allowlist", "status": "pass" if configured_admin_emails() else "fail",
                   "detail": "ADMIN_EMAILS is configured." if configured_admin_emails() else "Set ADMIN_EMAILS in Vercel before launch."})
    return jsonify(success=True, checks=checks)



def parse_video_chapters(raw_chapters, minimum=2):
    chapters = []
    for line_number, line in enumerate(str(raw_chapters or "").splitlines(), start=1):
        if not line.strip():
            continue
        parts = line.split("|", 1)
        if len(parts) != 2 or not parts[1].strip():
            raise ValueError(f"Chapter line {line_number} must use: 00:00 | Topic name.")
        stamp = parts[0].strip()
        match = re.fullmatch(r"(?:(\d{1,2}):)?([0-5]?\d):([0-5]\d)", stamp)
        if not match:
            raise ValueError(f"Invalid timestamp on chapter line {line_number}. Use MM:SS or HH:MM:SS.")
        hours = int(match.group(1) or 0)
        minutes = int(match.group(2))
        seconds = int(match.group(3))
        chapters.append({"timestamp": stamp, "seconds": hours * 3600 + minutes * 60 + seconds, "title": parts[1].strip()[:100]})
    if len(chapters) < minimum:
        raise ValueError("Add at least two chapters to test chapter navigation.")
    if any(chapters[i]["seconds"] <= chapters[i - 1]["seconds"] for i in range(1, len(chapters))):
        raise ValueError("Chapter timestamps must be in increasing order.")
    return chapters


@app.post("/api/admin/test-video/upload-url")
def create_admin_test_video_upload_url():
    user = current_user()
    if not user:
        return jsonify(success=False, message="Please log in first."), 401
    if not is_admin_user(user):
        return jsonify(success=False, message="Administrator access is required."), 403
    data = request.get_json(silent=True) or {}
    title = str(data.get("title", "")).strip()[:120]
    original = secure_filename(str(data.get("filename", "")))
    content_type = str(data.get("content_type", "")).lower()
    try:
        file_size = int(data.get("file_size", 0))
    except (TypeError, ValueError):
        file_size = 0
    if not title or not original:
        return jsonify(success=False, message="Enter a title and choose a video file."), 400
    if file_size <= 0 or file_size > VIDEO_MAX_BYTES:
        return jsonify(success=False, message="Choose a video no larger than 50 MB."), 413
    ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
    if ext not in ALLOWED_VIDEO_EXTENSIONS:
        return jsonify(success=False, message="Use MP4, WEBM, MOV or M4V video files."), 400
    allowed_types = {"video/mp4", "video/webm", "video/quicktime", "video/x-m4v", "application/octet-stream"}
    if content_type and content_type not in allowed_types:
        return jsonify(success=False, message="The selected file type is not supported."), 400
    try:
        chapters = parse_video_chapters(data.get("chapters", ""))
    except ValueError as error:
        return jsonify(success=False, message=str(error)), 400
    storage_path = f"admin-tests/{user['id']}/{uuid4().hex}.{ext}"
    try:
        result = storage_request("POST", f"/object/upload/sign/{VIDEO_BUCKET}/{storage_path}", {})
        token = result.get("token")
        if not token:
            raise RuntimeError("Supabase did not return an upload token.")
        upload_url = f"{SUPABASE_URL}/storage/v1/object/upload/sign/{VIDEO_BUCKET}/{storage_path}?token={token}"
    except Exception:
        app.logger.exception("Could not prepare admin test video upload")
        return jsonify(success=False, message="Could not prepare secure test upload. Check Supabase Storage configuration."), 503
    return jsonify(success=True, upload_url=upload_url, storage_path=storage_path,
                   title=title, filename=original, content_type=content_type or "application/octet-stream",
                   chapters=chapters)


@app.post("/api/admin/test-video/complete-upload")
def complete_admin_test_video_upload():
    user = current_user()
    if not user:
        return jsonify(success=False, message="Please log in first."), 401
    if not is_admin_user(user):
        return jsonify(success=False, message="Administrator access is required."), 403
    data = request.get_json(silent=True) or {}
    storage_path = str(data.get("storage_path", ""))
    if not re.fullmatch(rf"admin-tests/{user['id']}/[a-f0-9]+\.(mp4|webm|mov|m4v)", storage_path):
        return jsonify(success=False, message="Invalid test upload reference."), 400
    title = str(data.get("title", "")).strip()[:120]
    original = secure_filename(str(data.get("filename", "")))
    chapters = data.get("chapters")
    if not title or not original or not isinstance(chapters, list) or len(chapters) < 2:
        return jsonify(success=False, message="Test video details are incomplete."), 400
    try:
        storage_request("GET", f"/object/info/{VIDEO_BUCKET}/{storage_path}")
        preview_url = create_video_download_url(storage_path)
    except Exception:
        app.logger.exception("Could not verify admin test video in storage")
        return jsonify(success=False, message="The video could not be verified in Supabase Storage."), 503
    previous_path = session.get("admin_test_video_path")
    if previous_path and previous_path != storage_path:
        try:
            storage_request("DELETE", f"/object/{VIDEO_BUCKET}/{previous_path}")
        except Exception:
            app.logger.warning("Could not remove previous admin test video from storage")
    session["admin_test_video_path"] = storage_path
    session["admin_test_video_title"] = title
    session["admin_test_video_filename"] = original
    session["admin_test_video_chapters"] = chapters
    return jsonify(success=True, title=title, filename=original, chapters=chapters,
                   preview_url=preview_url,
                   message="Test video uploaded to private Supabase Storage. Preview it and try each chapter button.")


@app.get("/api/admin/test-video/preview")
def get_admin_test_video_preview():
    user = current_user()
    if not user:
        return jsonify(success=False, message="Please log in first."), 401
    if not is_admin_user(user):
        return jsonify(success=False, message="Administrator access is required."), 403
    storage_path = session.get("admin_test_video_path")
    if not storage_path or not re.fullmatch(rf"admin-tests/{user['id']}/[a-f0-9]+\.(mp4|webm|mov|m4v)", storage_path):
        return jsonify(success=False, message="No test video is saved in this session."), 404
    try:
        return jsonify(success=True, title=session.get("admin_test_video_title", "Test video"),
                       filename=session.get("admin_test_video_filename", ""),
                       chapters=session.get("admin_test_video_chapters", []),
                       preview_url=create_video_download_url(storage_path))
    except Exception:
        app.logger.exception("Could not create admin test video preview URL")
        return jsonify(success=False, message="Test video preview is temporarily unavailable."), 503


@app.post("/api/admin/test-video/clear")
def clear_admin_test_video():
    user = current_user()
    if not user:
        return jsonify(success=False, message="Please log in first."), 401
    if not is_admin_user(user):
        return jsonify(success=False, message="Administrator access is required."), 403
    storage_path = session.pop("admin_test_video_path", None)
    session.pop("admin_test_video_title", None)
    session.pop("admin_test_video_filename", None)
    session.pop("admin_test_video_chapters", None)
    if storage_path:
        try:
            storage_request("DELETE", f"/object/{VIDEO_BUCKET}/{storage_path}")
        except Exception:
            app.logger.exception("Could not clear admin test video from Supabase Storage")
            return jsonify(success=False, message="Could not delete the test video from Supabase Storage."), 503
    return jsonify(success=True, message="Admin test video cleared from private storage.")


@app.get("/api/skills")
def skills():
    q = request.args.get("q","").strip().lower()
    category = request.args.get("category","all").strip().lower()
    conn = db()
    rows = conn.execute("""
        SELECT id,name,category,description,level,owner_id,kind
        FROM skills
        WHERE (?='' OR lower(name) LIKE ? OR lower(description) LIKE ?)
          AND (?='all' OR lower(category)=?)
        ORDER BY kind='catalog' DESC, name
    """, (q, f"%{q}%", f"%{q}%", category, category)).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


def split_skills(value):
    return [part.strip() for part in (value or "").split(",") if part.strip()]

def skill_matches(items, target):
    target = (target or "").strip().lower()
    return [item for item in items if item.lower() == target or target in item.lower() or item.lower() in target]

@app.get("/api/matches")
def matches():
    user = current_user()
    if not user:
        return jsonify(success=False, message="Please log in to find peers."), 401

    mode = request.args.get("mode", "teach_me").strip().lower()
    query = request.args.get("q", "").strip().lower()
    if mode not in ("teach_me", "mutual", "teach_them"):
        mode = "teach_me"

    conn = db()
    mine = conn.execute("SELECT teach_skills, learn_skills FROM profiles WHERE user_id=?", (user["id"],)).fetchone()
    my_teach = split_skills(mine["teach_skills"] if mine else "")
    my_learn = split_skills(mine["learn_skills"] if mine else "")
    rows = conn.execute("""
        SELECT u.id, u.name, p.teach_skills, p.learn_skills, p.bio
        FROM users u JOIN profiles p ON p.user_id=u.id
        WHERE u.id != ?
        ORDER BY LOWER(u.name)
    """, (user["id"],)).fetchall()
    conn.close()

    results = []
    for row in rows:
        their_teach = split_skills(row["teach_skills"])
        their_learn = split_skills(row["learn_skills"])
        can_teach_you = []
        want_to_learn_from_you = []
        for wanted in my_learn:
            can_teach_you.extend(skill_matches(their_teach, wanted))
        for offered in my_teach:
            want_to_learn_from_you.extend(skill_matches(their_learn, offered))

        # Remove duplicate skill labels while preserving order.
        can_teach_you = list(dict.fromkeys(can_teach_you))
        want_to_learn_from_you = list(dict.fromkeys(want_to_learn_from_you))
        is_mutual = bool(can_teach_you and want_to_learn_from_you)

        if mode == "teach_me" and not can_teach_you:
            continue
        if mode == "teach_them" and not want_to_learn_from_you:
            continue
        if mode == "mutual" and not is_mutual:
            continue

        if query:
            searchable = " ".join([row["name"], row["bio"] or ""] + their_teach + their_learn).lower()
            if query not in searchable and not any(query in s.lower() for s in can_teach_you + want_to_learn_from_you):
                continue

        results.append({
            "id": row["id"],
            "name": row["name"],
            "teach_skills": their_teach,
            "learn_skills": their_learn,
            "bio": row["bio"] or "",
            "can_teach_you": can_teach_you,
            "want_to_learn_from_you": want_to_learn_from_you,
            "my_teach_match": want_to_learn_from_you,
            "mutual": is_mutual
        })
    return jsonify(success=True, matches=results, my_teach=my_teach, my_learn=my_learn)

@app.post("/api/signup")
def signup():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name","")).strip()
    email = str(data.get("email","")).strip().lower()
    password = str(data.get("password",""))
    if not name or not email or not password:
        return jsonify(success=False,message="Please fill all required fields."),400
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
        return jsonify(success=False,message="Enter a valid email address."),400
    if len(password) < 8:
        return jsonify(success=False,message="Password must contain at least 8 characters."),400
    conn = db()
    if conn.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone():
        conn.close()
        return jsonify(success=False,message="An account with this email already exists."),409
    cur = conn.execute("INSERT INTO users(name,email,password_hash) VALUES(?,?,?) RETURNING id",
                       (name,email,generate_password_hash(password)))
    uid = cur.fetchone()[0]
    conn.execute("INSERT INTO profiles(user_id) VALUES(?)",(uid,))
    conn.commit(); conn.close()
    session["user_id"] = uid
    return jsonify(success=True,message="Account created successfully!",user={"id":uid,"name":name,"email":email})

@app.post("/api/login")
def login():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email","")).strip().lower()
    password = str(data.get("password",""))
    conn = db()
    user = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
    conn.close()
    if not user or not check_password_hash(user["password_hash"],password):
        return jsonify(success=False,message="Invalid email or password."),401
    session["user_id"] = user["id"]
    return jsonify(success=True,message="Login successful!",user={"id":user["id"],"name":user["name"],"email":user["email"]})

@app.get("/api/me")
def me():
    user = current_user()
    if not user:
        return jsonify(logged_in=False)
    conn=db()
    profile=conn.execute("SELECT * FROM profiles WHERE user_id=?",(user["id"],)).fetchone()
    conn.close()
    return jsonify(logged_in=True,user=dict(user),profile=dict(profile) if profile else {},is_admin=is_admin_user(user))

@app.post("/api/logout")
def logout():
    session.clear()
    return jsonify(success=True,message="Logged out successfully.")

@app.post("/api/profile")
def save_profile():
    user=current_user()
    if not user: return jsonify(success=False,message="Please log in first."),401
    data=request.get_json(silent=True) or {}
    conn=db()
    conn.execute("""INSERT INTO profiles(user_id,teach_skills,learn_skills,bio)
                    VALUES(?,?,?,?)
                    ON CONFLICT(user_id) DO UPDATE SET
                    teach_skills=excluded.teach_skills,
                    learn_skills=excluded.learn_skills,
                    bio=excluded.bio""",
                 (user["id"],str(data.get("teach_skills","")).strip(),
                  str(data.get("learn_skills","")).strip(),str(data.get("bio","")).strip()))
    conn.commit(); conn.close()
    return jsonify(success=True,message="Profile saved successfully.")

@app.post("/api/sessions")
def create_session():
    user=current_user()
    if not user: return jsonify(success=False,message="Please log in first."),401
    data=request.get_json(silent=True) or {}
    skill=str(data.get("skill","")).strip()
    goal=str(data.get("goal","")).strip()
    if not skill: return jsonify(success=False,message="Enter a session skill."),400
    conn=db()
    cur=conn.execute("INSERT INTO learning_sessions(user_id,skill,goal) VALUES(?,?,?) RETURNING id",(user["id"],skill,goal))
    sid=cur.fetchone()[0]
    conn.commit(); conn.close()
    return jsonify(success=True,message="Learning session created.",id=sid)

@app.post("/api/notes")
def save_note():
    user=current_user()
    if not user: return jsonify(success=False,message="Please log in first."),401
    content=str((request.get_json(silent=True) or {}).get("content","")).strip()
    if not content: return jsonify(success=False,message="Write a note first."),400
    conn=db(); conn.execute("INSERT INTO notes(user_id,content) VALUES(?,?)",(user["id"],content)); conn.commit(); conn.close()
    return jsonify(success=True,message="Notes saved successfully.")

@app.post("/api/reflections")
def save_reflection():
    user=current_user()
    if not user: return jsonify(success=False,message="Please log in first."),401
    content=str((request.get_json(silent=True) or {}).get("content","")).strip()
    if not content: return jsonify(success=False,message="Write your reflection first."),400
    conn=db(); conn.execute("INSERT INTO reflections(user_id,content) VALUES(?,?)",(user["id"],content)); conn.commit(); conn.close()
    return jsonify(success=True,message="Reflection saved successfully.")

@app.get("/api/dashboard")
def dashboard():
    user=current_user()
    if not user: return jsonify(success=False,message="Please log in first."),401
    conn=db()
    p=conn.execute("SELECT * FROM profiles WHERE user_id=?",(user["id"],)).fetchone()
    sessions=conn.execute("SELECT COUNT(*) FROM learning_sessions WHERE user_id=?",(user["id"],)).fetchone()[0]
    notes=conn.execute("SELECT COUNT(*) FROM notes WHERE user_id=?",(user["id"],)).fetchone()[0]
    reflections=conn.execute("SELECT COUNT(*) FROM reflections WHERE user_id=?",(user["id"],)).fetchone()[0]
    conn.close()
    teach=[x.strip() for x in (p["teach_skills"] if p else "").split(",") if x.strip()]
    learn=[x.strip() for x in (p["learn_skills"] if p else "").split(",") if x.strip()]
    return jsonify(success=True,name=user["name"],teachCount=len(teach),learnCount=len(learn),
                   sessions=sessions,notes=notes,reflections=reflections,teachSkills=teach,learnSkills=learn)


def exchange_for_user(conn, exchange_id, user_id):
    return conn.execute("""SELECT * FROM peer_exchanges WHERE id=? AND
        (requester_id=? OR peer_id=?)""", (exchange_id,user_id,user_id)).fetchone()

@app.post("/api/exchanges")
def create_exchange():
    user=current_user()
    if not user: return jsonify(success=False,message="Please log in first."),401
    data=request.get_json(silent=True) or {}
    try: peer_id=int(data.get("peer_id"))
    except (TypeError,ValueError): return jsonify(success=False,message="Choose a valid peer."),400
    teaches=str(data.get("teaches"," ")).strip()
    learns=str(data.get("learns"," ")).strip()
    if not teaches or not learns: return jsonify(success=False,message="Choose both skills for the exchange."),400
    if peer_id==user["id"]: return jsonify(success=False,message="You cannot start an exchange with yourself."),400
    conn=db()
    peer=conn.execute("SELECT id FROM users WHERE id=?",(peer_id,)).fetchone()
    if not peer: conn.close(); return jsonify(success=False,message="Student not found."),404
    existing=conn.execute("""SELECT id FROM peer_exchanges WHERE
        ((requester_id=? AND peer_id=?) OR (requester_id=? AND peer_id=?)) AND status IN ('pending','accepted')""",
        (user["id"],peer_id,peer_id,user["id"])).fetchone()
    if existing: conn.close(); return jsonify(success=False,message="An exchange request already exists with this student."),409
    cur=conn.execute("INSERT INTO peer_exchanges(requester_id,peer_id,requester_teaches,requester_learns) VALUES(?,?,?,?) RETURNING id",
                     (user["id"],peer_id,teaches,learns))
    eid=cur.fetchone()[0]
    conn.commit(); conn.close()
    return jsonify(success=True,message="Skill exchange request sent! The other student must accept before videos can be shared.",id=eid)

@app.get("/api/exchanges")
def list_exchanges():
    user=current_user()
    if not user: return jsonify(success=False,message="Please log in first."),401
    conn=db()
    rows=conn.execute("""SELECT e.*, a.name AS requester_name, b.name AS peer_name
        FROM peer_exchanges e JOIN users a ON a.id=e.requester_id JOIN users b ON b.id=e.peer_id
        WHERE e.requester_id=? OR e.peer_id=? ORDER BY e.created_at DESC""",(user["id"],user["id"])).fetchall()
    result=[]
    for row in rows:
        item=dict(row); item["is_requester"]=(row["requester_id"]==user["id"])
        vids=conn.execute("SELECT id,uploader_id,skill,title,original_name,created_at,chapters FROM exchange_videos WHERE exchange_id=? ORDER BY created_at DESC",(row["id"],)).fetchall()
        item["videos"]=[]
        for video_row in vids:
            video_item=dict(video_row)
            try: video_item["chapters"]=json.loads(video_item.get("chapters") or "[]")
            except (TypeError,ValueError): video_item["chapters"]=[]
            watched=conn.execute("SELECT position_seconds,duration_seconds,completed_at,updated_at FROM exchange_video_views WHERE video_id=? AND user_id=?",(video_item["id"],user["id"])).fetchone()
            video_item["watched_by_me"]=bool(watched and watched["completed_at"])
            video_item["watch_position_seconds"]=float(watched["position_seconds"] or 0) if watched else 0
            video_item["watch_duration_seconds"]=float(watched["duration_seconds"] or 0) if watched else 0
            item["videos"].append(video_item)
        result.append(item)
    conn.close(); return jsonify(success=True,exchanges=result)

@app.post("/api/exchanges/<int:exchange_id>/respond")
def respond_exchange(exchange_id):
    user=current_user()
    if not user: return jsonify(success=False,message="Please log in first."),401
    action=str((request.get_json(silent=True) or {}).get("action",""))
    if action not in ("accept","reject"): return jsonify(success=False,message="Choose accept or reject."),400
    conn=db(); ex=conn.execute("SELECT * FROM peer_exchanges WHERE id=?",(exchange_id,)).fetchone()
    if not ex: conn.close(); return jsonify(success=False,message="Exchange not found."),404
    if ex["peer_id"]!=user["id"]: conn.close(); return jsonify(success=False,message="Only the invited student can respond."),403
    if ex["status"]!="pending": conn.close(); return jsonify(success=False,message="This request has already been answered."),409
    status="accepted" if action=="accept" else "rejected"
    conn.execute("UPDATE peer_exchanges SET status=? WHERE id=?",(status,exchange_id)); conn.commit(); conn.close()
    return jsonify(success=True,message="Exchange accepted. You can now share videos." if action=="accept" else "Exchange request declined.")

@app.post("/api/exchanges/<int:exchange_id>/videos/upload-url")
def create_exchange_video_upload_url(exchange_id):
    user = current_user()
    if not user:
        return jsonify(success=False, message="Please log in first."), 401
    data = request.get_json(silent=True) or {}
    title = str(data.get("title", "")).strip()
    skill = str(data.get("skill", "")).strip()
    original = secure_filename(str(data.get("filename", "")))
    content_type = str(data.get("content_type", "")).lower()
    try:
        file_size = int(data.get("file_size", 0))
    except (TypeError, ValueError):
        file_size = 0
    chapters = []
    raw_chapters = str(data.get("chapters", "")).strip()
    if not title or not skill or not original:
        return jsonify(success=False, message="Enter a video title, skill and choose a video file."), 400
    if file_size <= 0 or file_size > VIDEO_MAX_BYTES:
        return jsonify(success=False, message="Choose a video smaller than 50 MB for the current Supabase Free storage limit."), 413
    ext = original.rsplit(".", 1)[-1].lower() if "." in original else ""
    if ext not in ALLOWED_VIDEO_EXTENSIONS:
        return jsonify(success=False, message="Use MP4, WEBM, MOV or M4V video files."), 400
    allowed_types = {"video/mp4", "video/webm", "video/quicktime", "video/x-m4v", "application/octet-stream"}
    if content_type and content_type not in allowed_types:
        return jsonify(success=False, message="The selected file type is not supported."), 400
    for line_number, line in enumerate(raw_chapters.splitlines(), start=1):
        if not line.strip():
            continue
        parts = line.split("|", 1)
        if len(parts) != 2 or not parts[1].strip():
            return jsonify(success=False, message=f"Chapter line {line_number} must use: 00:00 | Topic name."), 400
        stamp = parts[0].strip()
        match = re.fullmatch(r"(?:(\d{1,2}):)?([0-5]?\d):([0-5]\d)", stamp)
        if not match:
            return jsonify(success=False, message=f"Invalid timestamp on chapter line {line_number}. Use MM:SS or HH:MM:SS."), 400
        hours = int(match.group(1) or 0); minutes = int(match.group(2)); seconds = int(match.group(3))
        chapters.append({"timestamp": stamp, "seconds": hours * 3600 + minutes * 60 + seconds, "title": parts[1].strip()[:100]})
    if len(chapters) < 2:
        return jsonify(success=False, message="Add at least two chapters so learners can jump between sections."), 400
    if any(chapters[i]["seconds"] <= chapters[i-1]["seconds"] for i in range(1, len(chapters))):
        return jsonify(success=False, message="Chapter timestamps must be in increasing order."), 400
    conn = db()
    ex = exchange_for_user(conn, exchange_id, user["id"])
    if not ex:
        conn.close(); return jsonify(success=False, message="Exchange not found."), 404
    if ex["status"] != "accepted":
        conn.close(); return jsonify(success=False, message="The other student must accept the exchange before videos can be uploaded."), 403
    existing_count = conn.execute(
        "SELECT COUNT(*) FROM exchange_videos WHERE exchange_id=? AND uploader_id=? AND LOWER(TRIM(skill))=LOWER(TRIM(?))",
        (exchange_id, user["id"], skill)
    ).fetchone()[0]
    conn.close()
    if existing_count >= 5:
        return jsonify(success=False, message=f"You have reached the 5-video limit for {skill} in this exchange."), 409
    storage_path = f"exchange-storage/{exchange_id}/{user['id']}/{uuid4().hex}.{ext}"
    try:
        result = storage_request("POST", f"/object/upload/sign/{VIDEO_BUCKET}/{storage_path}", {})
        token = result.get("token")
        if not token:
            raise RuntimeError("Supabase did not return an upload token.")
        upload_url = f"{SUPABASE_URL}/storage/v1/object/upload/sign/{VIDEO_BUCKET}/{storage_path}?token={token}"
    except Exception as error:
        app.logger.exception("Could not create signed video upload URL")
        return jsonify(success=False, message=str(error) if "not configured" in str(error) else "Could not prepare secure video upload. Check Supabase Storage configuration."), 503
    return jsonify(success=True, upload_url=upload_url, storage_path=storage_path,
                   title=title, skill=skill, original_name=original, chapters=chapters,
                   content_type=content_type or "application/octet-stream")


@app.post("/api/exchanges/<int:exchange_id>/videos/complete-upload")
def complete_exchange_video_upload(exchange_id):
    user = current_user()
    if not user:
        return jsonify(success=False, message="Please log in first."), 401
    data = request.get_json(silent=True) or {}
    storage_path = str(data.get("storage_path", ""))
    if not re.fullmatch(rf"exchange-storage/{exchange_id}/{user['id']}/[a-f0-9]+\.(mp4|webm|mov|m4v)", storage_path):
        return jsonify(success=False, message="Invalid upload reference."), 400
    title = str(data.get("title", "")).strip()[:100]
    skill = str(data.get("skill", "")).strip()[:80]
    original = secure_filename(str(data.get("original_name", "")))
    chapters = data.get("chapters")
    if not title or not skill or not original or not isinstance(chapters, list) or len(chapters) < 2:
        return jsonify(success=False, message="Video details are incomplete. Please try uploading again."), 400
    conn = db()
    ex = exchange_for_user(conn, exchange_id, user["id"])
    if not ex or ex["status"] != "accepted":
        conn.close(); return jsonify(success=False, message="Accepted exchange not found."), 404
    existing_count = conn.execute(
        "SELECT COUNT(*) FROM exchange_videos WHERE exchange_id=? AND uploader_id=? AND LOWER(TRIM(skill))=LOWER(TRIM(?))",
        (exchange_id, user["id"], skill)
    ).fetchone()[0]
    if existing_count >= 5:
        conn.close(); return jsonify(success=False, message="You have reached the 5-video limit for this skill."), 409
    try:
        storage_request("GET", f"/object/info/{VIDEO_BUCKET}/{storage_path}")
        conn.execute("INSERT INTO exchange_videos(exchange_id,uploader_id,skill,title,filename,original_name,chapters) VALUES(?,?,?,?,?,?,?)",
                     (exchange_id, user["id"], skill, title, storage_path, original, json.dumps(chapters)))
        conn.commit()
    except Exception:
        conn.close()
        app.logger.exception("Could not finalize uploaded video")
        return jsonify(success=False, message="The video reached storage, but LearnLoop could not save its details. Please contact the admin before retrying."), 500
    conn.close()
    return jsonify(success=True, message="Video uploaded to your private skill exchange.")


@app.post("/api/exchanges/<int:exchange_id>/videos/<int:video_id>/progress")
def save_exchange_video_progress(exchange_id, video_id):
    user=current_user()
    if not user: return jsonify(success=False,message="Please log in first."),401
    data=request.get_json(silent=True) or {}
    try:
        position=max(0.0,float(data.get("position_seconds",0)))
        duration=max(0.0,float(data.get("duration_seconds",0)))
    except (TypeError,ValueError):
        return jsonify(success=False,message="Invalid video progress."),400
    if duration <= 0 or position > duration + 2:
        return jsonify(success=False,message="Invalid video playback position."),400
    position=min(position,duration)
    conn=db()
    ex=exchange_for_user(conn,exchange_id,user["id"])
    video=conn.execute("SELECT uploader_id FROM exchange_videos WHERE id=? AND exchange_id=?",(video_id,exchange_id)).fetchone() if ex and ex["status"]=="accepted" else None
    if not video:
        conn.close(); return jsonify(success=False,message="Video not found in this accepted exchange."),404
    if video["uploader_id"]==user["id"]:
        conn.close(); return jsonify(success=False,message="You do not need to track your own video."),403
    conn.execute("""INSERT INTO exchange_video_views(video_id,user_id,position_seconds,duration_seconds,updated_at)
        VALUES(?,?,?,?,CURRENT_TIMESTAMP::text)
        ON CONFLICT(video_id,user_id) DO UPDATE SET
        position_seconds=GREATEST(exchange_video_views.position_seconds,EXCLUDED.position_seconds),
        duration_seconds=GREATEST(exchange_video_views.duration_seconds,EXCLUDED.duration_seconds),
        updated_at=CURRENT_TIMESTAMP::text""",(video_id,user["id"],position,duration))
    conn.commit(); conn.close()
    return jsonify(success=True,position_seconds=position,duration_seconds=duration)


@app.post("/api/exchanges/<int:exchange_id>/videos/<int:video_id>/watched")
def mark_exchange_video_watched(exchange_id,video_id):
    user=current_user()
    if not user: return jsonify(success=False,message="Please log in first."),401
    data=request.get_json(silent=True) or {}
    try:
        position=float(data.get("position_seconds",0))
        duration=float(data.get("duration_seconds",0))
        played_ratio=float(data.get("played_ratio",0))
    except (TypeError,ValueError):
        return jsonify(success=False,message="Invalid completion details."),400
    if duration <= 0 or position < duration - 2 or played_ratio < 0.9:
        return jsonify(success=False,message="Play at least 90% of the video through to the end before marking it watched."),400
    conn=db()
    ex=exchange_for_user(conn,exchange_id,user["id"])
    video=conn.execute("SELECT uploader_id FROM exchange_videos WHERE id=? AND exchange_id=?",(video_id,exchange_id)).fetchone() if ex and ex["status"]=="accepted" else None
    if not video:
        conn.close(); return jsonify(success=False,message="Video not found in this accepted exchange."),404
    if video["uploader_id"]==user["id"]:
        conn.close(); return jsonify(success=False,message="You must watch your peer video, not your own."),403
    conn.execute("""INSERT INTO exchange_video_views(video_id,user_id,position_seconds,duration_seconds,completed_at,updated_at)
        VALUES(?,?,?,?,CURRENT_TIMESTAMP::text,CURRENT_TIMESTAMP::text)
        ON CONFLICT(video_id,user_id) DO UPDATE SET
        position_seconds=GREATEST(exchange_video_views.position_seconds,EXCLUDED.position_seconds),
        duration_seconds=GREATEST(exchange_video_views.duration_seconds,EXCLUDED.duration_seconds),
        completed_at=COALESCE(exchange_video_views.completed_at,CURRENT_TIMESTAMP::text),
        updated_at=CURRENT_TIMESTAMP::text""",(video_id,user["id"],position,duration))
    conn.commit(); conn.close()
    return jsonify(success=True,message="Video marked as watched.")

@app.get("/api/exchanges/<int:exchange_id>/videos/<int:video_id>")
def watch_exchange_video(exchange_id,video_id):
    user=current_user()
    if not user: return jsonify(success=False,message="Please log in first."),401
    conn=db(); ex=exchange_for_user(conn,exchange_id,user["id"])
    video=conn.execute("SELECT filename FROM exchange_videos WHERE id=? AND exchange_id=?",(video_id,exchange_id)).fetchone() if ex and ex["status"]=="accepted" else None
    conn.close()
    if not video: abort(404)
    if str(video["filename"]).startswith("exchange-storage/"):
        try:
            return redirect(create_video_download_url(video["filename"]))
        except Exception:
            app.logger.exception("Could not create signed video playback URL")
            return jsonify(success=False, message="Video playback is temporarily unavailable."), 503
    return send_from_directory(UPLOAD_DIR,video["filename"],conditional=True)


BASIC_LESSON_IDS = {"html","python","sql","security","passwords","figma","canva","speaking","communication"}
def issue_certificate(conn, uid, ctype, refid, title):
    old=conn.execute("SELECT code FROM certificates WHERE user_id=? AND certificate_type=? AND reference_id=?",(uid,ctype,str(refid))).fetchone()
    if old: return old["code"]
    code="LL-"+uuid4().hex[:4].upper()+"-"+uuid4().hex[:4].upper()
    conn.execute("INSERT INTO certificates(code,user_id,certificate_type,reference_id,title) VALUES(?,?,?,?,?)",(code,uid,ctype,str(refid),title))
    return code

@app.post("/api/lessons/<lesson_id>/complete")
def complete_basic_lesson(lesson_id):
    user=current_user()
    if not user: return jsonify(success=False,message="Log in to save course progress and receive a certificate."),401
    lesson_titles = {
        "html": "HTML: Build your first web page",
        "python": "Python: Variables, data and control flow",
        "sql": "SQL: Tables, queries and relationships",
        "security": "Cybersecurity: Threats and safe practices",
        "passwords": "Strong passwords, password managers and MFA",
        "figma": "UI/UX: User research, wireframes and usability",
        "canva": "Visual design: Layout, typography and contrast",
        "speaking": "Public speaking: Plan, present and improve",
        "communication": "Communication: Listening, questions and feedback"
    }
    if lesson_id not in lesson_titles:
        return jsonify(success=False,message="Unknown course."),404
    conn=db()
    conn.execute("INSERT INTO lesson_completions(user_id,lesson_id) VALUES(?,?) ON CONFLICT(user_id,lesson_id) DO NOTHING",(user["id"],lesson_id))
    course_code=issue_certificate(conn,user["id"],"basic_course",lesson_id,lesson_titles[lesson_id])
    count=conn.execute("SELECT COUNT(*) FROM lesson_completions WHERE user_id=?",(user["id"],)).fetchone()[0]
    overall_code=issue_certificate(conn,user["id"],"basics","all-lessons","LearnLoop Learn Basics Certificate") if count>=len(lesson_titles) else None
    conn.commit()
    conn.close()
    return jsonify(success=True,completed=count,total=len(lesson_titles),course_certificate_code=course_code,
                   overall_certificate_code=overall_code,message="Course completed. Your individual course certificate is ready.")



@app.post("/api/complete-lesson")
def complete_basic_lesson_compat():
    """Complete one Learn Basics course and issue its certificate."""
    user=current_user()
    if not user:
        return jsonify(success=False,message="Log in to save course progress and receive a certificate."),401
    data=request.get_json(silent=True) or {}
    lesson_id=data.get("lesson_id","")
    lesson_titles = {
        "html": "HTML: Build your first web page",
        "python": "Python: Variables, data and control flow",
        "sql": "SQL: Tables, queries and relationships",
        "security": "Cybersecurity: Threats and safe practices",
        "passwords": "Strong passwords, password managers and MFA",
        "figma": "UI/UX: User research, wireframes and usability",
        "canva": "Visual design: Layout, typography and contrast",
        "speaking": "Public speaking: Plan, present and improve",
        "communication": "Communication: Listening, questions and feedback"
    }
    if lesson_id not in lesson_titles:
        return jsonify(success=False,message="Unknown course."),404
    conn=None
    try:
        conn=db()
        conn.execute("INSERT INTO lesson_completions(user_id,lesson_id) VALUES(?,?) ON CONFLICT(user_id,lesson_id) DO NOTHING",(user["id"],lesson_id))
        course_code=issue_certificate(conn,user["id"],"basic_course",lesson_id,lesson_titles[lesson_id])
        count=conn.execute("SELECT COUNT(*) FROM lesson_completions WHERE user_id=?",(user["id"],)).fetchone()[0]
        overall_code=issue_certificate(conn,user["id"],"basics","all-lessons","LearnLoop Learn Basics Certificate") if count>=len(lesson_titles) else None
        conn.commit()
        return jsonify(success=True,completed=count,total=len(lesson_titles),course_certificate_code=course_code,
                       overall_certificate_code=overall_code,message="Course completed. Your individual course certificate is ready.")
    except Exception:
        if conn:
            try: conn.connection.rollback()
            except Exception: pass
        app.logger.exception("Learn Basics course completion failed")
        return jsonify(success=False,message="The database could not save this completion. Please try again in a moment."),500
    finally:
        if conn:
            conn.close()


@app.post("/api/lessons/sync-completions")
def sync_basic_lesson_completions():
    """Recover course completions saved in this browser before server certificates were enabled."""
    user=current_user()
    if not user:
        return jsonify(success=False,message="Please log in first."),401
    data=request.get_json(silent=True) or {}
    lesson_ids=data.get("lesson_ids",[])
    if not isinstance(lesson_ids,list):
        return jsonify(success=False,message="Invalid course progress."),400
    valid_ids=set(BASIC_LESSON_IDS)
    lesson_titles = {
        "html": "HTML: Build your first web page",
        "python": "Python: Variables, data and control flow",
        "sql": "SQL: Tables, queries and relationships",
        "security": "Cybersecurity: Threats and safe practices",
        "passwords": "Strong passwords, password managers and MFA",
        "figma": "UI/UX: User research, wireframes and usability",
        "canva": "Visual design: Layout, typography and contrast",
        "speaking": "Public speaking: Plan, present and improve",
        "communication": "Communication: Listening, questions and feedback"
    }
    completed_ids=list(dict.fromkeys(x for x in lesson_ids if isinstance(x,str) and x in valid_ids))
    conn=db()
    for lesson_id in completed_ids:
        conn.execute("INSERT INTO lesson_completions(user_id,lesson_id) VALUES(?,?) ON CONFLICT(user_id,lesson_id) DO NOTHING",(user["id"],lesson_id))
        issue_certificate(conn,user["id"],"basic_course",lesson_id,lesson_titles[lesson_id])
    count=conn.execute("SELECT COUNT(*) FROM lesson_completions WHERE user_id=?",(user["id"],)).fetchone()[0]
    overall_code=issue_certificate(conn,user["id"],"basics","all-lessons","LearnLoop Learn Basics Certificate") if count>=len(lesson_titles) else None
    conn.commit()
    conn.close()
    return jsonify(success=True,completed=count,total=len(lesson_titles),overall_certificate_code=overall_code)


@app.post("/api/certificates")
def complete_course_via_certificates():
    """Complete a Learn Basics course using the already deployed certificates API path."""
    user=current_user()
    if not user:
        return jsonify(success=False,message="Log in to save course progress and receive a certificate."),401
    data=request.get_json(silent=True) or {}
    lesson_id=data.get("lesson_id","")
    lesson_titles = {
        "html": "HTML: Build your first web page",
        "python": "Python: Variables, data and control flow",
        "sql": "SQL: Tables, queries and relationships",
        "security": "Cybersecurity: Threats and safe practices",
        "passwords": "Strong passwords, password managers and MFA",
        "figma": "UI/UX: User research, wireframes and usability",
        "canva": "Visual design: Layout, typography and contrast",
        "speaking": "Public speaking: Plan, present and improve",
        "communication": "Communication: Listening, questions and feedback"
    }
    if lesson_id not in lesson_titles:
        return jsonify(success=False,message="Unknown course."),400
    conn=None
    try:
        conn=db()
        conn.execute("INSERT INTO lesson_completions(user_id,lesson_id) VALUES(?,?) ON CONFLICT(user_id,lesson_id) DO NOTHING",(user["id"],lesson_id))
        course_code=issue_certificate(conn,user["id"],"basic_course",lesson_id,lesson_titles[lesson_id])
        count=conn.execute("SELECT COUNT(*) FROM lesson_completions WHERE user_id=?",(user["id"],)).fetchone()[0]
        overall_code=issue_certificate(conn,user["id"],"basics","all-lessons","LearnLoop Learn Basics Certificate") if count>=len(lesson_titles) else None
        conn.commit()
        return jsonify(success=True,completed=count,total=len(lesson_titles),course_certificate_code=course_code,
                       overall_certificate_code=overall_code,message="Course completed. Your individual course certificate is ready.")
    except Exception:
        if conn:
            try: conn.connection.rollback()
            except Exception: pass
        app.logger.exception("Certificate course completion failed")
        return jsonify(success=False,message="The database could not save this completion. Please try again."),500
    finally:
        if conn: conn.close()


@app.get("/api/certificates")
def my_certificates():
    user=current_user()
    if not user: return jsonify(success=False,message="Please log in first."),401
    conn=db(); rows=conn.execute("SELECT code,certificate_type,title,issued_at FROM certificates WHERE user_id=? ORDER BY issued_at DESC",(user["id"],)).fetchall()
    count=conn.execute("SELECT COUNT(*) FROM lesson_completions WHERE user_id=?",(user["id"],)).fetchone()[0]; conn.close()
    return jsonify(success=True,certificates=[dict(r) for r in rows],basics_completed=count,total_basics=len(BASIC_LESSON_IDS))

@app.post("/api/exchanges/<int:exchange_id>/complete")
def complete_exchange(exchange_id):
    user=current_user()
    if not user: return jsonify(success=False,message="Please log in first."),401
    conn=db(); ex=exchange_for_user(conn,exchange_id,user["id"])
    if not ex or ex["status"]!="accepted": conn.close(); return jsonify(success=False,message="Accepted exchange not found."),404
    peer_id=ex["peer_id"] if ex["requester_id"]==user["id"] else ex["requester_id"]
    peer_video_count=conn.execute("SELECT COUNT(*) FROM exchange_videos WHERE exchange_id=? AND uploader_id=?",(exchange_id,peer_id)).fetchone()[0]
    if peer_video_count<1:
        conn.close(); return jsonify(success=False,message="Your peer must upload at least one teaching video before you can complete this exchange."),400
    unwatched=conn.execute("""SELECT COUNT(*) FROM exchange_videos v
        LEFT JOIN exchange_video_views w ON w.video_id=v.id AND w.user_id=?
        WHERE v.exchange_id=? AND v.uploader_id=? AND w.completed_at IS NULL""",(user["id"],exchange_id,peer_id)).fetchone()[0]
    if unwatched:
        conn.close(); return jsonify(success=False,message=f"Watch all {peer_video_count} peer video(s) to the end before marking learning complete."),400
    conn.execute("INSERT INTO exchange_completions(exchange_id,user_id) VALUES(?,?) ON CONFLICT(exchange_id,user_id) DO NOTHING",(exchange_id,user["id"])); conn.commit()
    done=conn.execute("SELECT COUNT(*) FROM exchange_completions WHERE exchange_id=?",(exchange_id,)).fetchone()[0]
    if done>=2:
        # Give each participant a separate certificate for the skill they learned.
        requester_skill=str(ex["requester_learns"]).strip()
        peer_skill=str(ex["requester_teaches"]).strip()
        issue_certificate(conn,ex["requester_id"],"peer_exchange",exchange_id,
                          f"Peer Skill Exchange: {requester_skill}")
        issue_certificate(conn,ex["peer_id"],"peer_exchange",exchange_id,
                          f"Peer Skill Exchange: {peer_skill}")
    conn.commit(); conn.close()
    return jsonify(success=True,completed_by=done,certificate_ready=done>=2,message="Your completion is recorded. Waiting for the other student." if done<2 else "Both students completed the exchange. Certificates are ready!")

@app.get("/certificate/<code>")
def view_certificate(code):
    conn=db()
    row=conn.execute("SELECT c.*,u.name FROM certificates c JOIN users u ON u.id=c.user_id WHERE c.code=?",(code,)).fetchone()
    conn.close()
    if not row: return "Certificate not found.",404
    name=html.escape(row["name"])
    course=html.escape(row["title"])
    issued=html.escape(str(row["issued_at"]))
    cert_code=html.escape(row["code"])
    verify_url=request.host_url.rstrip("/")+"/verify/"+row["code"]
    return f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>LearnLoop Certificate</title>
    <style>
    *{{box-sizing:border-box}}body{{margin:0;padding:34px;background:#f1f1f1;color:#202020;font-family:Georgia,'Times New Roman',serif}}
    .certificate{{position:relative;max-width:1050px;min-height:720px;margin:0 auto;background:#fff;padding:18px;border:1px solid #b8a16a;box-shadow:0 8px 30px rgba(0,0,0,.08)}}
    .inner{{min-height:682px;border:5px double #9b8248;padding:58px 70px;text-align:center;display:flex;flex-direction:column;align-items:center;justify-content:center;position:relative}}
    .brand{{font-family:Arial,sans-serif;font-size:19px;letter-spacing:7px;font-weight:700;color:#34445b;margin-bottom:24px}}
    .rule{{width:120px;border-top:2px solid #b49a5c;margin:12px auto 25px}}
    .eyebrow{{font:12px Arial,sans-serif;letter-spacing:4px;text-transform:uppercase;color:#777}}
    h1{{font-size:49px;font-weight:normal;letter-spacing:1px;color:#26364b;margin:12px 0 24px}}
    .presented{{font-size:17px;color:#555;margin:0 0 16px}}
    .student{{font-size:37px;font-weight:normal;color:#202b3a;border-bottom:1px solid #b49a5c;padding:0 30px 13px;min-width:360px;margin:0 0 24px}}
    .completion{{font-size:17px;color:#555;margin:0 0 12px}}
    .course{{font-size:29px;font-weight:bold;color:#26364b;margin:0 0 30px}}
    .date{{font:13px Arial,sans-serif;color:#666;margin:5px}}
    .certificate-id{{font:12px Arial,sans-serif;color:#444;letter-spacing:1px;margin-top:16px}}
    .verification{{font:11px Arial,sans-serif;color:#777;margin-top:9px;word-break:break-all}}
    button{{display:block;margin:22px auto 0;padding:12px 24px;background:#26364b;color:white;border:0;border-radius:3px;font:14px Arial,sans-serif;cursor:pointer}}
    @media(max-width:650px){{body{{padding:8px}}.certificate{{padding:8px}}.inner{{padding:32px 16px;min-height:620px}}h1{{font-size:35px}}.student{{font-size:28px;min-width:0;width:100%}}.course{{font-size:23px}}}}
    @media print{{body{{background:#fff;padding:0}}.certificate{{max-width:none;min-height:100vh;margin:0;box-shadow:none;border:1px solid #b8a16a;break-inside:avoid}}.inner{{min-height:calc(100vh - 36px)}}button{{display:none}}}}
    </style></head><body><main class="certificate"><section class="inner">
    <div class="brand">LEARNLOOP</div><div class="rule"></div>
    <div class="eyebrow">Certificate of Completion</div><h1>Certificate</h1>
    <p class="presented">This is to certify that</p><div class="student">{name}</div>
    <p class="completion">has successfully completed the course</p><h2 class="course">{course}</h2>
    <div class="rule"></div><p class="date">Date of completion: {issued}</p>
    <div class="certificate-id">CERTIFICATE ID: {cert_code}</div>
    <div class="verification">Verify authenticity: {html.escape(verify_url)}</div>
    </section></main><button onclick="window.print()">Print / Save as PDF</button></body></html>"""
@app.get("/verify/<code>")
def verify_certificate(code):
    conn=db(); row=conn.execute("SELECT c.code,c.title,c.issued_at,u.name FROM certificates c JOIN users u ON u.id=c.user_id WHERE c.code=?",(code,)).fetchone(); conn.close()
    if not row: return jsonify(valid=False,message="Certificate code not found."),404
    return jsonify(valid=True,certificate=dict(row),message="Valid LearnLoop certificate.")

init_db()  # Populate the skill catalogue in the configured Supabase PostgreSQL database.

if __name__=="__main__":
    app.run(host="127.0.0.1",port=5000,debug=True)
