from __future__ import annotations
import os
import json
import re
import requests
import logging
import sys
import subprocess
import psycopg2
import uuid
import threading
from urllib.parse import urlparse
from datetime import datetime, timezone, timedelta
from pathlib import Path
from flask import Flask, request, jsonify, render_template, redirect, url_for, session, flash
from dotenv import load_dotenv
from git import GitCommandError
from werkzeug.security import generate_password_hash, check_password_hash
from functools import wraps
from flask_mail import Mail, Message

# Your application's core logic
from crew import AiBuildPredictorWithAgents
from auto_fix import AutoFixer, clone_or_use_local
from langchain_google_genai import ChatGoogleGenerativeAI
from tools.github_agent import GitHubAgent
from github_fixer import GitHubAutoFixer
from tools.bitbucket_agent import BitbucketAgent
from bitbucket_fixer import BitbucketAutoFixer


load_dotenv()
GEMINI_MODEL = os.getenv("GEMINI_MODEL")

# --- Basic Setup ---
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[logging.StreamHandler(sys.stdout)])
log = logging.getLogger(__name__)

app = Flask(__name__, template_folder=os.path.join(Path(__file__).parent.parent.parent, "templates"))
app.secret_key = os.getenv("FLASK_SECRET_KEY", "a_super_secret_key_for_development")
app.permanent_session_lifetime = timedelta(minutes=10)

@app.after_request

def refresh_session(response):
    if 'user_id' in session:
        session.modified = True
    return response
    
def add_header(response):
    response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    response.headers['Pragma'] = 'no-cache'
    response.headers['Expires'] = '0'
    return response

# --- Database Functions ---
def get_db_connection():
    parsed = urlparse(os.getenv("DATABASE_URL"))
    conn = psycopg2.connect(dbname=parsed.path[1:], user=parsed.username, password=parsed.password, host=parsed.hostname, port=parsed.port)
    return conn

# In main.py

def init_db():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS predictions (
                id SERIAL PRIMARY KEY, timestamp TEXT, commit_id TEXT, description TEXT,
                prediction TEXT, recommendation TEXT, approved INTEGER DEFAULT 0,
                branch TEXT, fixes_json TEXT,
                source TEXT
            );
        """)

        cur.execute("""
            SELECT column_name 
            FROM information_schema.columns 
            WHERE table_name='predictions' AND column_name='repo_url';
        """)
        if cur.fetchone() is None:
            cur.execute("ALTER TABLE predictions ADD COLUMN repo_url TEXT;")
            log.info("Added 'repo_url' column to 'predictions' table.")
   

        cur.execute("""
            CREATE TABLE IF NOT EXISTS settings ( key TEXT PRIMARY KEY, value TEXT );
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id SERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL, email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK (role IN ('admin', 'user')),
                status TEXT NOT NULL DEFAULT 'pending', password_reset_token TEXT, password_reset_expiration TIMESTAMP
            );
        """)
        
        cur.execute("SELECT * FROM users WHERE username = 'admin'")
        if cur.fetchone() is None:
            admin_pass_hash = generate_password_hash('admin')
            cur.execute(
                "INSERT INTO users (username, email, password_hash, role, status) VALUES (%s, %s, %s, %s, %s)",
                ('admin', 'admin@example.com', admin_pass_hash, 'admin', 'active')
            )
        conn.commit()
        log.info("Database initialized successfully.")
    finally:
        cur.close()
        conn.close()

def insert_ai_fix_prediction(cur, original_commit_id, new_commit_id, fixes_json_string, recommendation):
    cur.execute("""
        INSERT INTO predictions (
            timestamp, commit_id, description, prediction,
            recommendation, approved, branch, fixes_json,
            source, repo_url
        ) 
        SELECT 
            %s, %s, description, prediction,
            %s, 2, branch, %s,
            'AI-Fix', repo_url
        FROM predictions
        WHERE commit_id = %s
    """, (
        datetime.utcnow().isoformat(),
        new_commit_id,
        "AI-Fixed",
        "SUCCESS",
        recommendation,
        fixes_json_string,
        original_commit_id[:7]
    ))


def get_setting(key: str, default=None):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT value FROM settings WHERE key = %s", (key,))
        row = cur.fetchone()
        return row[0] if row else default
    finally:
        cur.close()
        conn.close()

def _insert(short: str, desc: str, pred: str, rec: str, branch: str, fixes_json: str, source: str, repo_url: str):
    approved_status = 0
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "INSERT INTO predictions(timestamp, commit_id, description, prediction, recommendation, approved, branch, fixes_json, source, repo_url) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (datetime.now(timezone.utc).isoformat(), short, desc, pred, rec, approved_status, branch, fixes_json, source, repo_url)
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()

# --- Authentication Decorators ---
def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session or session.get('role') != 'admin':
            flash("Admin access is required for this page.", "danger")
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

# --- BACKGROUND ANALYSIS ---
def run_analysis_in_background(app_context, commit_info):
    with app_context:
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            log.info(f"BACKGROUND: Starting analysis for commit {commit_info['short']}...")
            results = crew.run(git_diff=commit_info['diff_text'])
            
            pred = results.get("prediction_status", "UNKNOWN").upper()
            reason = results.get("prediction_summary_and_risks", "No summary provided.").strip()
            recommendation_raw = results.get("developer_recommendations", "").strip()

            remediation_text = ""
            json_match = re.search(r'\[.*\]', recommendation_raw, re.DOTALL)
            fixes_json_for_db = "[]"
            
            if json_match:
                json_string = json_match.group(0)
                fixes_json_for_db = json_string
                try:
                    fixes = json.loads(json_string)
                    if isinstance(fixes, list) and fixes:
                        formatted_fixes = [f'File: {fix.get("file", "N/A")}\nFix: {fix.get("fix", "N/A")}' for fix in fixes]
                        remediation_text = "\n\n".join(formatted_fixes)
                    else:
                        remediation_text = "No specific remediation steps provided."
                except json.JSONDecodeError:
                    remediation_text = recommendation_raw
            else:
                remediation_text = recommendation_raw
            
            rec_for_db = f"Reason: {reason}\n\nRemediation:\n{remediation_text}"
            
            cur.execute(
                "UPDATE predictions SET prediction=%s, recommendation=%s, fixes_json=%s WHERE commit_id=%s",
                (pred, rec_for_db.strip(), fixes_json_for_db, commit_info['short'])
            )
            conn.commit()
            log.info(f"BACKGROUND: Finished analysis for commit {commit_info['short']}.")
        except Exception as e:
            log.error(f"BACKGROUND ERROR for {commit_info['short']}: {e}", exc_info=True)
            cur.execute(
                "UPDATE predictions SET prediction='ERROR', recommendation=%s WHERE commit_id=%s",
                (f"An error occurred during analysis: {e}", commit_info['short'])
            )
            conn.commit()
        finally:
            cur.close()
            conn.close()

# --- AI & Agent Initialization ---
GEMINI_API_KEY = get_setting("GOOGLE_API_KEY")
if not GEMINI_API_KEY:
    log.error("GOOGLE_API_KEY not found in settings! CrewAI will fail.")

crew = AiBuildPredictorWithAgents(api_key=GEMINI_API_KEY, llm_model_name=GEMINI_MODEL, temperature=0.5)
autofixer_llm = ChatGoogleGenerativeAI(model=GEMINI_MODEL, temperature=0.5, client_options={"api_key": GEMINI_API_KEY})

# --- GitLab Agent Class ---
class GitLabAgent:
    def __init__(self):
        self.base = get_setting("GITLAB_URL", "").rstrip("/")
        self.token = get_setting("GITLAB_TOKEN")
        self.proj = get_setting("GITLAB_PROJECT_ID")

    def diff(self, sha: str):
        url = f"{self.base}/api/v4/projects/{self.proj}/repository/commits/{sha}/diff"
        r = requests.get(url, headers={"PRIVATE-TOKEN": self.token}, timeout=20)
        r.raise_for_status()
        return r.json()
        
# --- USER MANAGEMENT & CORE ROUTES ---
@app.route("/")
def index():
    if 'user_id' in session:
        return redirect(url_for('admin_dashboard' if session.get('role') == 'admin' else 'user_dashboard'))
    return redirect(url_for('login'))

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username")
        password = request.form.get("password")
        role = request.form.get("role", "user")
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT id, password_hash, role FROM users WHERE username = %s AND role = %s AND status = 'active'", (username, role))
        user = cur.fetchone()
        cur.close()
        conn.close()
        if user and check_password_hash(user[1], password):
            session.permanent = True
            session['user_id'] = user[0]
            session['username'] = username
            session['role'] = user[2]
            flash("Logged in successfully!", "success")
            return redirect(url_for('admin_dashboard' if user[2] == 'admin' else 'user_dashboard'))
        else:
            flash("Invalid credentials or account not active/found for the selected role.", "danger")
            return redirect(url_for('login', role=role))
    return render_template("login.html")

@app.route("/register", methods=["GET", "POST"])
def user_register():
    if request.method == "POST":
        username = request.form.get("username")
        email = request.form.get("email")
        password = request.form.get("password")
        password_hash = generate_password_hash(password)
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            cur.execute(
                "INSERT INTO users (username, email, password_hash, role, status) VALUES (%s, %s, %s, %s, %s)",
                (username, email, password_hash, 'user', 'active')
            )
            conn.commit()
            flash("Account created successfully! Please log in.", "success")
            return redirect(url_for('login'))
        except psycopg2.IntegrityError:
            flash("Username or email already exists.", "danger")
        finally:
            cur.close()
            conn.close()
    return render_template("user_register.html")

@app.route("/admin/register", methods=["GET", "POST"])
def admin_register():
    if request.method == "POST":
        username = request.form.get("username")
        email = request.form.get("email")
        password = request.form.get("password")
        password_hash = generate_password_hash(password)
        conn = get_db_connection()
        cur = conn.cursor()
        try:
            cur.execute(
                "INSERT INTO users (username, email, password_hash, role, status) VALUES (%s, %s, %s, %s, %s)",
                (username, email, password_hash, 'admin', 'pending')
            )
            conn.commit()
            flash("Admin registration request submitted. An existing admin must approve your account.", "info")
            return redirect(url_for('login', role='admin'))
        except psycopg2.IntegrityError:
            flash("Username or email already exists.", "danger")
        finally:
            cur.close()
            conn.close()
    return render_template("admin_register.html")

@app.route("/logout")
@login_required
def logout():
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for('login'))

@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == 'POST':
        email = request.form.get('email')
        conn = get_db_connection()
        cur = conn.cursor()
        cur.execute("SELECT id FROM users WHERE email = %s AND status = 'active'", (email,))
        user = cur.fetchone()
        if user:
            token = str(uuid.uuid4())
            expiration = datetime.now(timezone.utc) + timedelta(hours=1)
            cur.execute(
                "UPDATE users SET password_reset_token = %s, password_reset_expiration = %s WHERE email = %s",
                (token, expiration, email)
            )
            conn.commit()
            reset_url = url_for('reset_password', token=token, _external=True)
            log.info(f"--- PASSWORD RESET LINK GENERATED ---\nUser Email: {email}\nReset Link: {reset_url}\n------------------------------------")
        
        flash('If an account with that email exists, a password reset link has been generated for the administrator to share.', 'info')
        cur.close()
        conn.close()
        return redirect(url_for('login'))
    return render_template("forgot_password.html")
    
@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT id, password_reset_expiration FROM users WHERE password_reset_token = %s", (token,))
        user_data = cur.fetchone()
        if not user_data or datetime.now(timezone.utc) > user_data[1]:
            flash('The password reset link is invalid or has expired.', 'danger')
            return redirect(url_for('login'))
        if request.method == 'POST':
            password = request.form.get('password')
            password_hash = generate_password_hash(password)
            cur.execute(
                "UPDATE users SET password_hash = %s, password_reset_token = NULL, password_reset_expiration = NULL WHERE id = %s",
                (password_hash, user_data[0])
            )
            conn.commit()
            flash('Your password has been reset successfully. Please log in.', 'success')
            return redirect(url_for('login'))
    finally:
        cur.close()
        conn.close()
    return render_template("reset_password.html", token=token)

# --- DASHBOARD & ADMIN ROUTES ---
@app.route("/admin/dashboard")
@admin_required
def admin_dashboard():
    conn = get_db_connection()
    cur = conn.cursor()
    entries = []
    try:
        cur.execute("SELECT * FROM predictions ORDER BY timestamp DESC")
        rows = cur.fetchall()
        if rows:
            columns = [desc[0] for desc in cur.description]
            entries = [dict(zip(columns, row)) for row in rows]
    finally:
        cur.close()
        conn.close()
    return render_template("dashboard.html", entries=entries)

# ----------------- USER DAHBOARD ROUTE (ADMIN) --------------------

@app.route("/user/dashboard")
@login_required
def user_dashboard():
    conn = get_db_connection()
    cur = conn.cursor()
    entries = []
    try:
        cur.execute("SELECT * FROM predictions ORDER BY timestamp DESC")
        rows = cur.fetchall()
        if rows:
            columns = [desc[0] for desc in cur.description]
            entries = [dict(zip(columns, row)) for row in rows]
    finally:
        cur.close()
        conn.close()
    return render_template("user_dashboard.html", entries=entries)

# ----------------- ADMIN USERS ROUTE (ADMIN) --------------------

@app.route("/admin/users")
@admin_required
def admin_users():
    conn = get_db_connection()
    cur = conn.cursor()
    users = []
    try:
        cur.execute("SELECT id, username, email, role, status FROM users ORDER BY id")
        rows = cur.fetchall()
        if rows:
            columns = [desc[0] for desc in cur.description]
            users = [dict(zip(columns, row)) for row in rows]
    finally:
        cur.close()
        conn.close()
    return render_template("admin_users.html", users=users)

# ----------------- ADMIN SETTINGS ROUTE (ADMIN) --------------------

@app.route("/admin/settings", methods=["GET", "POST"])
@admin_required
def admin_settings():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        if request.method == "POST":
            keys_to_update = [
                "GITLAB_URL", "GITLAB_PROJECT_ID", "GITLAB_TOKEN", 
                "GITLAB_REPO_URL", "GITLAB_USERNAME", "GITLAB_ACTUAL_REPO_URL", "AUTO_FIX_PASSWORD",
                "GITHUB_TOKEN", "GITHUB_REPO_OWNER", "GITHUB_REPO_NAME", "GITHUB_REPO_URL",
                "BITBUCKET_WORKSPACE", "BITBUCKET_REPO_SLUG", "BITBUCKET_ACCESS_TOKEN", "BITBUCKET_BOT_EMAIL", "BITBUCKET_REPO_URL"
            ]
            for key in keys_to_update:
                value = request.form.get(key)
                if value is not None:
                    sql = "INSERT INTO settings (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;"
                    cur.execute(sql, (key, value))
            conn.commit()
            flash("Settings updated successfully!", "success")
            return redirect(url_for('admin_settings'))

        cur.execute("SELECT key, value FROM settings")
        settings = dict(cur.fetchall())
    finally:
        cur.close()
        conn.close()
    return render_template("admin_settings.html", settings=settings)

# ----------------- ADMIN APPROVE ROUTE (ADMIN) --------------------

@app.route("/admin/approvals")
@admin_required
def admin_approvals():
    conn = get_db_connection()
    cur = conn.cursor()
    pending_admins = []
    try:
        cur.execute("SELECT id, username, email FROM users WHERE role = 'admin' AND status = 'pending' ORDER BY id")
        rows = cur.fetchall()
        if rows:
            columns = [desc[0] for desc in cur.description]
            pending_admins = [dict(zip(columns, row)) for row in rows]
    finally:
        cur.close()
        conn.close()
    return render_template("admin_approvals.html", pending_admins=pending_admins)

# ----------------- ADMIN APPROVE ROUTE (ADMIN) --------------------

@app.route("/admin/approve/<int:user_id>", methods=["POST"])
@admin_required
def approve_admin(user_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("UPDATE users SET status = 'active' WHERE id = %s", (user_id,))
        conn.commit()
        flash("Admin account approved successfully.", "success")
    finally:
        cur.close()
        conn.close()
    return redirect(url_for('admin_approvals'))

# ----------------- ADMIN REJECT ROUTE (ADMIN) --------------------

@app.route("/admin/reject/<int:user_id>", methods=["POST"])
@admin_required
def reject_admin(user_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
        conn.commit()
        flash("Admin registration rejected.", "success")
    finally:
        cur.close()
        conn.close()
    return redirect(url_for('admin_approvals'))

# ----------------- CLEAR OLD ENTRIES ROUTE (ADMIN) --------------------

@app.route("/clear-old", methods=["POST"])
@admin_required
def clear_old():
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("DELETE FROM predictions")
        conn.commit()
        flash("All prediction entries have been deleted.", "success")
    finally:
        cur.close()
        conn.close()
    return redirect(url_for('dashboard'))

# ----------------- DELETE USER ROUTE (ADMIN) --------------------

@app.route("/delete-user/<int:user_id>", methods=["POST"])
@admin_required
def delete_user(user_id):
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT username FROM users WHERE id = %s", (user_id,))
        user = cur.fetchone()
        if user:
            username = user[0]
            if username == 'admin':
                flash("The default admin account cannot be deleted.", "danger")
                return redirect(url_for('admin_users'))
            cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
            conn.commit()
            flash(f"User '{username}' has been deleted successfully.", "success")
        else:
            flash("User not found.", "warning")
    except Exception as e:
        log.error(f"Error deleting user {user_id}: {e}")
        flash("An error occurred while trying to delete the user.", "danger")
    finally:
        cur.close()
        conn.close()
    return redirect(url_for('admin_users'))

# ----------------- GITLAB WEBHOOK ROUTE --------------------
@app.route("/gitlab-webhook", methods=["POST"])
def gitlab_webhook():
    pl = request.get_json()
    if not pl or "commits" not in pl: return jsonify({"status": "Invalid payload"}), 400
    
    conn = get_db_connection()
    cur = conn.cursor()
    
    try:
        repo_url = pl.get("project", {}).get("git_http_url", "")
        branch = pl.get("ref", "refs/heads/unknown").split("/")[-1]
        gla = GitLabAgent()
    
   
        for c in pl["commits"]:
            author_name = c.get("author", {}).get("name", "")
            short = c["id"][:7]
            commit_message = c.get("message", "No commit message provided.")

            if "ai fixer bot" in author_name.lower() or "fix(ai):" in commit_message.lower():
                log.info(f"Recording successful auto-fix commit {short} from AI Fixer Bot.")    
                #log.info(f"Recording successful auto-fix commit {short} without re-analysis.")
                _insert(
                    short=short, 
                    desc=commit_message, 
                    pred="SUCCESS",
                    rec="This commit was generated by the AI Auto-Fixer to correct a previous failure.",
                    branch=branch, 
                    fixes_json="[]",
                    source='gitlab', 
                    repo_url=repo_url
                )
                continue

            _insert(
                short=short, desc=commit_message, pred="ANALYZING...",
                rec="AI analysis is in progress...",
                branch=branch, fixes_json="[]", source='gitlab', repo_url=repo_url
            )

            diff_data = gla.diff(c["id"])
            diff_text = ""
            for d in diff_data:
                filename = d.get("new_path") or d.get("old_path")
                file_diff = d.get("diff", "")
                diff_text += f"\nFile: `{filename}`\n```diff\n{file_diff}\n```\n"

            commit_info = {'short': short, 'diff_text': diff_text}
            thread = threading.Thread(target=run_analysis_in_background, args=(app.app_context(), commit_info))
            thread.start()
            
            conn.commit() 
    finally:
        cur.close()
        conn.close()

    return jsonify({"status": "Analysis Started"}), 200

# ----------------------- GITHUB WEBHOOK ROUTE -------------- 
@app.route("/github-webhook", methods=["POST"])
def github_webhook():
    pl = request.get_json()
    if not pl or "commits" not in pl:
        return jsonify({"error": "Invalid payload"}), 400

    conn = get_db_connection()
    cur = conn.cursor()

    try:
        repo_url = pl.get("repository", {}).get("clone_url", "")
        branch = pl.get("ref", "refs/heads/unknown").split("/")[-1]
        gh_agent = GitHubAgent(get_setting_func=get_setting)

        for c in pl["commits"]:
            author_name = c.get("author", {}).get("name", "Unknown Author")
            short = c["id"][:7]
            full_sha = c["id"]
            commit_message = c.get("message", "No commit message provided.")

            # --- START: CORRECTED LOGIC FOR AI COMMITS ---
            if "ai fixer bot" in author_name.lower() or "fix(ai):" in commit_message.lower():
                log.info(f"Recording successful auto-fix commit {short} from AI Fixer Bot.")
                _insert(
                    short=short,
                    desc=commit_message,
                    pred="SUCCESS",
                    rec="This commit was generated by the AI Auto-Fixer to correct a previous failure.",
                    branch=branch,
                    fixes_json="[]",
                    source='github',
                    repo_url=repo_url
                )
                continue  
      
            _insert(
                short=short, desc=commit_message, pred="ANALYZING...",
                rec="AI analysis is in progress...", branch=branch, fixes_json="[]",
                source='github', repo_url=repo_url
            )

            raw_diff_text = gh_agent.get_commit_diff(full_sha)
            cleaned_diff_text = re.sub(r' (a|b)/', ' ', raw_diff_text)

            if not cleaned_diff_text:
                log.error(f"Could not retrieve diff for GitHub commit {short}.")
                cur.execute(
                    "UPDATE predictions SET prediction='ERROR', recommendation=%s WHERE commit_id=%s",
                    ("Failed to retrieve diff from GitHub.", short)
                )
                continue

            commit_info = {'short': short, 'diff_text': cleaned_diff_text}
            thread = threading.Thread(
                target=run_analysis_in_background, args=(app.app_context(), commit_info)
            )
            thread.start()

        conn.commit()

    finally:
        cur.close()
        conn.close()

    return jsonify({"status": "Analysis Started"}), 200


# ----------------- BITBUCKET WEBHOOK ROUTE --------------------
@app.route("/bitbucket-webhook", methods=["POST"])
def bitbucket_webhook():
    pl = request.get_json()
    if not pl or "push" not in pl:
        return jsonify({"status": "Invalid payload"}), 400

    try:
        change = pl["push"]["changes"][0]
        branch = change.get("new", {}).get("name", "unknown")
        repo_url = pl.get("repository", {}).get("links", {}).get("html", {}).get("href", "")
        
        bb_agent = BitbucketAgent(get_setting_func=get_setting)

        for commit in change.get("commits", []):
            author_name = commit.get("author", {}).get("raw", "Unknown Author")
            short = commit["hash"][:7]
            full_sha = commit["hash"]
            commit_message = commit.get("message", "No commit message provided.")

            # --- START: CORRECTED LOGIC FOR AI COMMITS ---
            if "ai fixer bot" in author_name.lower() or "fix(ai):" in commit_message.lower():
                log.info(f"Recording successful auto-fix commit {short} from AI Fixer Bot.")
                _insert(
                    short=short, 
                    desc=commit_message, 
                    pred="SUCCESS",
                    rec="This commit was generated by the AI Auto-Fixer to correct a previous failure.",
                    branch=branch, 
                    fixes_json="[]",
                    source='bitbucket', 
                    repo_url=repo_url
                )
                continue # Skip to the next commit

            _insert(
                short=short, desc=commit_message, pred="ANALYZING...",
                rec="AI analysis is in progress...", branch=branch, fixes_json="[]",
                source='bitbucket', repo_url=repo_url
            )
    
            diff_text = bb_agent.get_commit_diff(full_sha)
            
            if not diff_text:
                log.error(f"Could not retrieve diff for Bitbucket commit {short}.")
                conn = get_db_connection()
                cur = conn.cursor()
                cur.execute(
                    "UPDATE predictions SET prediction='ERROR', recommendation=%s WHERE commit_id=%s",
                    ("Failed to retrieve diff from Bitbucket.", short)
                )
                conn.commit()
                cur.close()
                conn.close()
                continue

            commit_info = {'short': short, 'diff_text': diff_text}
            thread = threading.Thread(target=run_analysis_in_background, args=(app.app_context(), commit_info))
            thread.start()

    except (IndexError, KeyError) as e:
        log.error(f"Error parsing Bitbucket payload: {e}")
        return jsonify({"status": "Error parsing payload"}), 400

    return jsonify({"status": "Analysis Started"}), 200

# ----------------- APPROVE FIX ROUTE --------------------

@app.route("/approve-fix", methods=["POST"])
@login_required
def approve_fix():
    d = request.get_json()
    auto_fix_password = get_setting("AUTO_FIX_PASSWORD")
    if not auto_fix_password or d.get("password") != auto_fix_password:
        return jsonify({"status": "Unauthorized"}), 401
    
    cid = d.get("commit_id", "")[:7]
    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT prediction FROM predictions WHERE commit_id=%s", (cid,))
        row = cur.fetchone()
        if not row:
            return jsonify({"status": "commit not found"}), 404
        if row[0] != "FAILURE":
            return jsonify({"status": "No fix needed, prediction was not FAILURE"}), 400
            
        cur.execute("UPDATE predictions SET approved=1 WHERE commit_id=%s", (cid,))
        conn.commit()
    finally:
        cur.close()
        conn.close()
    return jsonify({"status": "Approved"}), 200

# ----------------- AUTO FIX ROUTE --------------------

@app.route("/auto-fix", methods=["POST"])
@login_required 
def autofix():
    d = request.get_json()
    auto_fix_password = get_setting("AUTO_FIX_PASSWORD", "Zxcvbnm")
    if d.get("password") != auto_fix_password:
        return jsonify({"status": "Unauthorized"}), 401

    full_sha = d.get("commit_id", "")
    branch_name = d.get("branch_name", "")
    source = d.get("source", "gitlab")

    if not branch_name:
        return jsonify({"status": "Branch name was not provided."}), 400

    conn = get_db_connection()
    cur = conn.cursor()
    
    try:
        # Step 1: Approve the commit first
        cur.execute("UPDATE predictions SET approved=1 WHERE commit_id=%s AND prediction='FAILURE'", (full_sha[:7],))
        conn.commit()

        # Step 2: Immediately fetch the data for the fixer
        cur.execute("SELECT approved, fixes_json, repo_url FROM predictions WHERE commit_id=%s", (full_sha[:7],))
        row = cur.fetchone()
        if not row or not row[0] == 1:
            return jsonify({"status": "Commit not found or not in a state that can be fixed."}), 404

        fixes_json_string = row[1]
        commit_repo_url = row[2]
        
        # Determine the source by comparing the commit's URL to the settings
        status = "Fixer did not run."
        github_repo_url = get_setting("GITHUB_REPO_URL", "").rstrip('/').lower()
        gitlab_repo_url = get_setting("GITLAB_REPO_URL", "").rstrip('/').lower()
        bitbucket_repo_url = get_setting("BITBUCKET_REPO_URL", "").rstrip('/').lower()
        cleaned_commit_repo_url = commit_repo_url.rstrip('/').lower()

        if cleaned_commit_repo_url == github_repo_url:
            source = "github"
        elif cleaned_commit_repo_url == gitlab_repo_url:
            source = "gitlab"
        elif cleaned_commit_repo_url == bitbucket_repo_url:
            source = "bitbucket"
        else:
            log.error(f"[AUTO-FIX] Mismatched repo URL. Commit URL: {commit_repo_url}, Expected GitHub: {github_repo_url}, GitLab: {gitlab_repo_url}, BitBucket: {bitbucket_repo_url}")
            return jsonify({"status": "Unknown or mismatched repo URL."}), 400

        status = f"No fixer available for the source '{source}'."

        # --- Dispatcher Logic ---
        if source == 'github':
            log.info("Dispatching to GitHubAutoFixer...")
            fixer = GitHubAutoFixer(
                token=get_setting("GITHUB_TOKEN"),
                repo_owner=get_setting("GITHUB_REPO_OWNER"),
                repo_name=get_setting("GITHUB_REPO_NAME"),
                branch=branch_name,
                llm=autofixer_llm
            )
            status = fixer.apply_fixes(fixes_json_string)

        elif source == 'gitlab':
            log.info("Dispatching to GitLab AutoFixer...")
            repo_url = get_setting("GITLAB_ACTUAL_REPO_URL") or get_setting("GITLAB_REPO_URL")
            gitlab_username = get_setting("GITLAB_USERNAME")
            gitlab_token = get_setting("GITLAB_TOKEN")
            repo_path = clone_or_use_local(repo_url, gitlab_username, gitlab_token, branch_name)
            fixer = AutoFixer(
                repo_path=repo_path, branch=branch_name,
                gitlab_username=gitlab_username, gitlab_token=gitlab_token,
                llm=autofixer_llm
            )
            status = fixer.apply_fixes(fixes_json_string, repo_url)
            
        elif source == 'bitbucket':
            log.info("Dispatching to Bitbucket AutoFixer...")
            fixer = BitbucketAutoFixer(
                workspace=get_setting("BITBUCKET_WORKSPACE"),
                repo_slug=get_setting("BITBUCKET_REPO_SLUG"),
                access_token=get_setting("BITBUCKET_ACCESS_TOKEN"),
                bot_email=get_setting("BITBUCKET_BOT_EMAIL"),
                branch=branch_name,
                llm=autofixer_llm
            )
            status = fixer.apply_fixes(fixes_json_string)

        # --- START: CORRECTED DATABASE UPDATE LOGIC ---
        if "successfully" in status:
            cur.execute("UPDATE predictions SET approved=2 WHERE commit_id=%s", (full_sha[:7],))
        else:
            cur.execute("UPDATE predictions SET recommendation=%s WHERE commit_id=%s", (status, full_sha[:7]))
        conn.commit()

    except Exception as e:
        log.error(f"Auto-fix process error: {e}", exc_info=True)
        status = f"A critical error occurred during the auto-fix process."
    finally:
        cur.close()
        conn.close()

    return jsonify({"status": status})


# --- Application Startup ---
if __name__ == "__main__":
    with app.app_context():
        init_db()
    app.run(host="0.0.0.0", port=5090, debug=True)
