import os, re, json, sqlite3, requests
from flask import Flask, render_template, request, jsonify, session, redirect, url_for
from bs4 import BeautifulSoup
from urllib.parse import urlparse
app = Flask(__name__, template_folder='.')
app.secret_key = os.environ.get("SECRET_KEY", "change-this-secret-before-deploying")
DB_PATH = os.environ.get("DB_PATH", "products.db")
APP_PASSWORD = os.environ.get("APP_PASSWORD", "")

def db():
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con

def init_db():
    with db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            label TEXT NOT NULL DEFAULT '',
            url1 TEXT NOT NULL,
            url2 TEXT NOT NULL,
            result1 TEXT,
            result2 TEXT,
            last_checked TEXT
        )""")
init_db()

@app.before_request
def protect():
    if APP_PASSWORD and request.endpoint not in ("login", "static") and not session.get("logged_in"):
        if request.endpoint == "health": return
        return redirect(url_for("login"))

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if request.form.get("password") == APP_PASSWORD:
            session["logged_in"] = True
            return redirect(url_for("home"))
        return render_template("login.html", error="رمز ورود درست نیست.")
    return render_template("login.html", error="")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

@app.route("/health")
def health():
    return "ok"

@app.route("/")
def home():
    with db() as con:
        products = con.execute("SELECT * FROM products ORDER BY id DESC").fetchall()
    return render_template("index.html", products=[dict(x) for x in products])

def price_number(value):
    if value is None: return None
    s = str(value).replace(",", "").replace("٬", "").strip()
    m = re.search(r"\d+(?:\.\d+)?", s)
    return float(m.group()) if m else None

def extract(url):
    if not url or urlparse(url).scheme not in ("http", "https"):
        return {"error": "لینک معتبر نیست."}
    headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
    try:
        resp = requests.get(url, headers=headers, timeout=22)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")
        found = {"name": None, "price": None, "currency": None, "url": url}
        scripts = soup.find_all("script", type="application/ld+json")
        queue = []
        for tag in scripts:
            try:
                obj = json.loads(tag.string or tag.get_text())
                queue.extend(obj if isinstance(obj, list) else [obj])
            except Exception:
                pass
        while queue:
            obj = queue.pop(0)
            if isinstance(obj, dict):
                if isinstance(obj.get("@graph"), list): queue.extend(obj["@graph"])
                typ = obj.get("@type", [])
                if isinstance(typ, str): typ = [typ]
                if "Product" in typ:
                    found["name"] = obj.get("name") or found["name"]
                    offers = obj.get("offers", {})
                    if isinstance(offers, list): offers = offers[0] if offers else {}
                    if isinstance(offers, dict):
                        found["price"] = price_number(offers.get("price") or offers.get("lowPrice"))
                        found["currency"] = offers.get("priceCurrency")
        def meta(*keys):
            for key in keys:
                tag = soup.find("meta", attrs={"property": key}) or soup.find("meta", attrs={"name": key})
                if tag and tag.get("content"): return tag["content"]
        found["name"] = found["name"] or meta("og:title", "twitter:title") or (soup.title.get_text(" ", strip=True) if soup.title else "نام کالا پیدا نشد")
        if found["price"] is None:
            found["price"] = price_number(meta("product:price:amount", "og:price:amount"))
        found["currency"] = found["currency"] or meta("product:price:currency", "og:price:currency")
        if found["price"] is None:
            tag = soup.select_one('[itemprop="price"]')
            if tag: found["price"] = price_number(tag.get("content") or tag.get_text(" ", strip=True))
        return found
    except requests.RequestException:
        return {"error": "صفحه دریافت نشد؛ ممکن است سایت دسترسی خودکار را مسدود کرده باشد.", "url": url}
    except Exception as e:
        return {"error": "خطا هنگام خواندن صفحه: " + str(e), "url": url}

@app.post("/api/products")
def add_product():
    data = request.get_json(force=True)
    label, u1, u2 = (data.get(k, "").strip() for k in ("label", "url1", "url2"))
    if not u1 or not u2: return jsonify(error="برای هر کالا باید هر دو لینک وارد شود."), 400
    if not u1.startswith(("http://","https://")) or not u2.startswith(("http://","https://")):
        return jsonify(error="هر دو لینک باید با http:// یا https:// شروع شوند."), 400
    with db() as con:
        cur = con.execute("INSERT INTO products(label,url1,url2) VALUES(?,?,?)", (label, u1, u2))
        pid = cur.lastrowid
    return jsonify(id=pid, message="ذخیره شد.")

@app.delete("/api/products/<int:pid>")
def delete_product(pid):
    with db() as con: con.execute("DELETE FROM products WHERE id=?", (pid,))
    return jsonify(ok=True)

@app.post("/api/compare")
def compare_all():
    with db() as con:
        rows = con.execute("SELECT * FROM products ORDER BY id").fetchall()
    results = []
    for row in rows:
        a, b = extract(row["url1"]), extract(row["url2"])
        winner = None
        diff = None
        if a.get("price") is not None and b.get("price") is not None:
            diff = abs(a["price"] - b["price"])
            winner = "سایت اول ارزان‌تر است" if a["price"] < b["price"] else ("سایت دوم ارزان‌تر است" if b["price"] < a["price"] else "قیمت‌ها برابرند")
        item = {"id": row["id"], "label": row["label"], "site1": a, "site2": b, "winner": winner, "difference": diff}
        results.append(item)
        with db() as con:
            con.execute("UPDATE products SET result1=?, result2=?, last_checked=CURRENT_TIMESTAMP WHERE id=?",
                        (json.dumps(a, ensure_ascii=False), json.dumps(b, ensure_ascii=False), row["id"]))
    return jsonify(results=results, count=len(results))

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
