import os, sqlite3, json
from datetime import datetime
from functools import wraps
from flask import Flask, g, render_template, request, redirect, session, url_for, flash
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-me")
DB = "skillbridge.db"
AREAS = ["Programming", "Database", "Networking"]
LEVELS = ["Beginner", "Developing", "Intermediate", "Proficient", "Advanced"]
# Objective 2: score (%) -> level
def classify(pct):
    for i, cut in enumerate([20, 40, 60, 80]):
        if pct < cut: return LEVELS[i]
    return LEVELS[4]

def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB); g.db.row_factory = sqlite3.Row
    return g.db
@app.teardown_appcontext
def close(_):
    d = g.pop("db", None)
    if d: d.close()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT, email TEXT UNIQUE, pw TEXT, role TEXT DEFAULT 'student');
CREATE TABLE IF NOT EXISTS questions(id INTEGER PRIMARY KEY, area TEXT, kind TEXT DEFAULT 'mcq', text TEXT,
  a TEXT, b TEXT, c TEXT, d TEXT, answer TEXT);
CREATE TABLE IF NOT EXISTS results(id INTEGER PRIMARY KEY, user_id INT, area TEXT, pct REAL, level TEXT, taken_at TEXT);
CREATE TABLE IF NOT EXISTS roles(id INTEGER PRIMARY KEY, name TEXT UNIQUE, programming INT, database INT, networking INT);
CREATE TABLE IF NOT EXISTS resources(id INTEGER PRIMARY KEY, area TEXT, level TEXT, title TEXT, kind TEXT, url TEXT);
"""
def init():
    c = sqlite3.connect(DB); c.executescript(SCHEMA)
    if not c.execute("SELECT 1 FROM users").fetchone():
        c.execute("INSERT INTO users(name,email,pw,role) VALUES('Admin','admin@school.edu',?,'admin')",
                  (generate_password_hash("admin123"),))
        # target levels: 0=Beginner .. 4=Advanced
        for r in [("Web Developer",3,2,1),("Software Engineer",4,2,1),("Database Developer",2,4,1),("Network Administrator",1,1,4)]:
            c.execute("INSERT INTO roles(name,programming,database,networking) VALUES(?,?,?,?)", r)
        qs = [("Programming","Which keyword defines a function in Python?","def","func","fun","define","a"),
              ("Programming","What does len([1,2,3]) return?","2","3","4","Error","b"),
              ("Database","Which SQL clause filters rows?","ORDER BY","GROUP BY","WHERE","JOIN","c"),
              ("Database","A primary key must be...","Unique","Nullable","Repeated","Text only","a"),
              ("Networking","Which protocol resolves domain names?","FTP","DNS","SMTP","DHCP","b"),
              ("Networking","How many bits in an IPv4 address?","16","64","32","128","c")]
        for q in qs:
            c.execute("INSERT INTO questions(area,text,a,b,c,d,answer) VALUES(?,?,?,?,?,?,?)", q)
        for r in [("Programming","Beginner","Python basics tutorial","Tutorial","https://docs.python.org/3/tutorial/"),
                  ("Database","Beginner","SQL basics","Tutorial","https://www.w3schools.com/sql/"),
                  ("Networking","Beginner","Networking fundamentals","Course","https://www.netacad.com/")]:
            c.execute("INSERT INTO resources(area,level,title,kind,url) VALUES(?,?,?,?,?)", r)
    c.commit(); c.close()

def login_required(admin=False):
    def deco(f):
        @wraps(f)
        def w(*a, **k):
            if "uid" not in session: return redirect(url_for("login"))
            if admin and session.get("role") != "admin": return "Forbidden", 403
            return f(*a, **k)
        return w
    return deco

@app.route("/")
def index(): return redirect(url_for("dashboard") if "uid" in session else url_for("login"))

@app.route("/register", methods=["GET","POST"])
def register():
    if request.method == "POST":
        try:
            db().execute("INSERT INTO users(name,email,pw) VALUES(?,?,?)",
                (request.form["name"], request.form["email"], generate_password_hash(request.form["pw"])))
            db().commit(); return redirect(url_for("login"))
        except sqlite3.IntegrityError: flash("Email already registered")
    return render_template("register.html")

@app.route("/login", methods=["GET","POST"])
def login():
    if request.method == "POST":
        u = db().execute("SELECT * FROM users WHERE email=?", (request.form["email"],)).fetchone()
        if u and check_password_hash(u["pw"], request.form["pw"]):
            session.update(uid=u["id"], role=u["role"], name=u["name"]); return redirect(url_for("dashboard"))
        flash("Invalid credentials")
    return render_template("login.html")

@app.route("/logout")
def logout(): session.clear(); return redirect(url_for("login"))

# Objective 1: assessment
@app.route("/assess/<area>", methods=["GET","POST"])
@login_required()
def assess(area):
    qs = db().execute("SELECT * FROM questions WHERE area=?", (area,)).fetchall()
    if request.method == "POST":
        right = sum(1 for q in qs if request.form.get(f"q{q['id']}") == q["answer"])
        pct = 100 * right / max(len(qs), 1)
        db().execute("INSERT INTO results(user_id,area,pct,level,taken_at) VALUES(?,?,?,?,?)",
            (session["uid"], area, pct, classify(pct), datetime.utcnow().isoformat(timespec="seconds")))
        db().commit(); return redirect(url_for("dashboard"))
    return render_template("assess.html", area=area, qs=qs)

def latest(uid):
    rows = db().execute("""SELECT r.* FROM results r JOIN (SELECT area, MAX(id) mid FROM results
        WHERE user_id=? GROUP BY area) m ON r.id=m.mid""", (uid,)).fetchall()
    return {r["area"]: r for r in rows}

# Objective 3: skill gap
def gaps(uid, role):
    cur = latest(uid); out = []
    for area in AREAS:
        have = LEVELS.index(cur[area]["level"]) if area in cur else 0
        need = role[area.lower()]
        out.append(dict(area=area, have=LEVELS[have], need=LEVELS[need], gap=max(need - have, 0)))
    return sorted(out, key=lambda x: -x["gap"])

# Objective 4: recommendations (rule-based + optional AI explanation)
def ai_explain(role_name, gap_list):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key: return "Set ANTHROPIC_API_KEY to enable AI explanations."
    try:
        import anthropic
        msg = anthropic.Anthropic(api_key=key).messages.create(
            model="claude-sonnet-4-5", max_tokens=500,
            messages=[{"role":"user","content":f"A CCS student wants to become a {role_name}. Skill gaps: {json.dumps(gap_list)}. "
                       "Give a short prioritized study plan with a weekly schedule and explain why each skill matters."}])
        return msg.content[0].text
    except Exception as e:
        return f"AI unavailable: {e}"

@app.route("/dashboard")
@login_required()
def dashboard():
    cur = latest(session["uid"])
    hist = db().execute("SELECT * FROM results WHERE user_id=? ORDER BY id DESC", (session["uid"],)).fetchall()
    return render_template("dashboard.html", areas=AREAS, cur=cur, hist=hist)

# Objective 5: roadmap + progress
@app.route("/roadmap", methods=["GET","POST"])
@login_required()
def roadmap():
    roles = db().execute("SELECT * FROM roles").fetchall()
    role = db().execute("SELECT * FROM roles WHERE id=?", (request.values.get("role", roles[0]["id"]),)).fetchone()
    g_ = gaps(session["uid"], role)
    recs = []
    for x in g_:
        if x["gap"]:
            recs += db().execute("SELECT * FROM resources WHERE area=?", (x["area"],)).fetchall()
    explain = ai_explain(role["name"], g_) if request.method == "POST" else None
    return render_template("roadmap.html", roles=roles, role=role, gaps=g_, recs=recs, explain=explain)

# Objective 6: admin
@app.route("/admin", methods=["GET","POST"])
@login_required(admin=True)
def admin():
    d = db()
    if request.method == "POST":
        f = request.form
        if f["what"] == "question":
            d.execute("INSERT INTO questions(area,text,a,b,c,d,answer) VALUES(?,?,?,?,?,?,?)",
                (f["area"], f["text"], f["a"], f["b"], f["c"], f["d"], f["answer"]))
        elif f["what"] == "resource":
            d.execute("INSERT INTO resources(area,level,title,kind,url) VALUES(?,?,?,?,?)",
                (f["area"], f["level"], f["title"], f["kind"], f["url"]))
        elif f["what"] == "role":
            d.execute("INSERT OR REPLACE INTO roles(name,programming,database,networking) VALUES(?,?,?,?)",
                (f["name"], f["p"], f["d"], f["n"]))
        d.commit()
    stats = d.execute("SELECT area, level, COUNT(*) n FROM results GROUP BY area, level").fetchall()
    return render_template("admin.html", areas=AREAS, levels=LEVELS, stats=stats,
        qs=d.execute("SELECT * FROM questions").fetchall(), roles=d.execute("SELECT * FROM roles").fetchall())

if __name__ == "__main__":
    init(); app.run(debug=True)
