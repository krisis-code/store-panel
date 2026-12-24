#!/usr/bin/env python3
"""Web panel for store.py: see where both stores stand and enter the keys. It cannot publish anything.

panel.py                run the panel on port 8000
panel.py user NAME      create the account, or give it a new first password
"""
import base64, hashlib, hmac, json, mimetypes, os, secrets, sys, time
from functools import wraps
from threading import Lock, Thread
from urllib.parse import quote

from flask import Flask, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

import cloudflare, instagram, plesk, store

BASE = os.environ.get("BASE_PATH", "").rstrip("/")
HTTPS = os.environ.get("INSECURE_HTTP") != "1"
PROXIES = int(os.environ.get("PROXIES", "1"))
PHONE = os.environ.get("PHONE_URL", "")  # optional: a test phone page on this same site, shown in the menu
WINDOW, TRIES = 900, 6
KEY_FILES = {"uygulama": ["app.json"], "apple": ["apple.p8", "apple.json"], "google": ["google.json"], "codemagic": ["codemagic.token"], "github": ["github.token"],
             "instagram": ["instagram.json"], "plesk": ["plesk.json"], "cloudflare": ["cloudflare.token"]}
STAGES = ["Hazırlık", "İnceleme", "Onay", "Yayında"]
STATES = {  # state: (stage, text, tone)
    "PREPARE_FOR_SUBMISSION": (0, "Hazırlanıyor, henüz gönderilmedi", "wait"),
    "READY_FOR_REVIEW": (0, "Gönderilmeye hazır", "wait"),
    "DEVELOPER_REJECTED": (0, "İncelemeden geri çekildi", "wait"),
    "INVALID_BINARY": (0, "Yüklenen dosya geçersiz", "bad"),
    "WAITING_FOR_REVIEW": (1, "İnceleme sırasında bekliyor", "wait"),
    "IN_REVIEW": (1, "Apple şu an inceliyor", "wait"),
    "REJECTED": (1, "Apple reddetti", "bad"),
    "METADATA_REJECTED": (1, "Mağaza bilgileri reddedildi", "bad"),
    "ACCEPTED": (2, "Onaylandı", "good"),
    "PENDING_DEVELOPER_RELEASE": (2, "Onaylandı, yayınlamanı bekliyor", "good"),
    "PENDING_APPLE_RELEASE": (2, "Onaylandı, Apple yayınlayacak", "good"),
    "PROCESSING_FOR_DISTRIBUTION": (2, "Onaylandı, mağazaya hazırlanıyor", "good"),
    "PROCESSING_FOR_APP_STORE": (2, "Onaylandı, mağazaya hazırlanıyor", "good"),
    "READY_FOR_DISTRIBUTION": (3, "Yayında", "good"),
    "READY_FOR_SALE": (3, "Yayında", "good"),
}
TRACKS = {"production": "Herkese açık", "beta": "Açık test", "alpha": "Kapalı test", "internal": "İç test", "qa": "İç test"}
RELEASES = {"completed": "Yayında", "inProgress": "Kademeli dağıtılıyor", "halted": "Durduruldu", "draft": "Taslak"}

mimetypes.add_type("application/manifest+json", ".webmanifest")
app = Flask(__name__)
_lock, _failed, _recent = Lock(), {}, {}


# ---------- account ----------

def account():
    try:
        return json.loads((store.KEYS / "panel.json").read_text())
    except FileNotFoundError:
        return None


def set_password(user, password, must_change):
    """must_change is for a first password from the shell: that also ends the second step, for an owner who lost the phone."""
    old = account() or {}
    second = {} if must_change else {k: old[k] for k in ("code_key", "code_last", "spare") if k in old}
    store.save_key("panel.json", json.dumps({
        "user": user, "password": generate_password_hash(password), "must_change": must_change,
        "epoch": old.get("epoch", 0) + 1, "secret": old.get("secret") or secrets.token_hex(32), **second}))


def code_at(key, step):
    """The six digits an authenticator app shows (RFC 6238)."""
    digest = hmac.new(base64.b32decode(key), step.to_bytes(8, "big"), hashlib.sha1).digest()
    at = digest[-1] & 15
    return f"{(int.from_bytes(digest[at:at + 4], 'big') & 0x7fffffff) % 1000000:06d}"


def step_of(key, code):
    now = int(time.time()) // 30
    return next((s for s in (now, now - 1, now + 1) if secrets.compare_digest(code_at(key, s).encode(), code.encode())), None)


def second_step(me, code):
    """True when no second step is on, or the code is right. A code and a spare code work only once."""
    if not me.get("code_key"):
        return True
    code = "".join(code.split()).lower()[:40]
    with _lock:
        me = account()
        step = step_of(me["code_key"], code)
        if step is not None and step > me.get("code_last", 0):
            store.save_key("panel.json", json.dumps({**me, "code_last": step}))
            return True
        spare = hashlib.sha256(code.encode()).hexdigest()
        if spare in me.get("spare", []):
            store.save_key("panel.json", json.dumps({**me, "spare": [s for s in me["spare"] if s != spare]}))
            return True
    return False


def wrong():
    with _lock:
        _failed.setdefault(request.remote_addr, []).append(time.time())


def blocked(address):
    with _lock:
        now = time.time()
        for known in [a for a, times in _failed.items() if now - times[-1] > WINDOW]:
            del _failed[known]
        return len([t for t in _failed.get(address, []) if now - t < WINDOW]) >= TRIES


@app.before_request
def guard():
    me = account()
    if not me:
        abort(503)
    if request.endpoint == "static":
        return None
    g.me = me if session.get("epoch") == me["epoch"] else None
    if request.method == "POST":
        sent = request.form.get("csrf", "")
        if not session.get("csrf") or not secrets.compare_digest(sent.encode(), session["csrf"].encode()):
            flash("Sayfa eskimişti, yeniden dene.", "bad")
            return redirect(url_for("home" if g.me else "login"))
    if request.endpoint == "login":
        return None
    if not g.me:
        return ("", 401) if request.path.startswith("/veri/") else redirect(url_for("login"))
    if me["must_change"] and request.endpoint not in ("password", "logout"):
        return redirect(url_for("password"))
    return None


@app.context_processor
def page_values():
    if not app.secret_key:
        return {}
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return {"csrf": session["csrf"], "me": g.get("me"), "stages": STAGES, "phone": PHONE, "second": bool((account() or {}).get("code_key"))}


@app.after_request
def headers(response):
    response.headers["Content-Security-Policy"] = ("default-src 'none'; style-src 'self'; script-src 'self'; font-src 'self'; img-src 'self'; "
                                                   "connect-src 'self'; manifest-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["Referrer-Policy"] = "same-origin"
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/giris", methods=["GET", "POST"])
def login():
    if g.me:
        return redirect(url_for("home"))
    if request.method == "POST":
        if blocked(request.remote_addr):
            return render_template("login.html", error="Çok fazla yanlış deneme oldu. 15 dakika sonra yeniden dene."), 429
        me = account()
        right = check_password_hash(me["password"], request.form.get("password", "")[:200])
        right = right and secrets.compare_digest(request.form.get("user", "").strip().lower().encode(), me["user"].lower().encode())
        if right and second_step(me, request.form.get("code", "")):
            with _lock:
                _failed.pop(request.remote_addr, None)
            session.clear()
            session.permanent = True
            session["epoch"] = me["epoch"]
            app.logger.warning("signed in from %s", request.remote_addr)
            return redirect(url_for("home"))
        wrong()
        app.logger.warning("wrong sign-in from %s", request.remote_addr)
        return render_template("login.html", error="Bilgilerden biri yanlış."), 401
    return render_template("login.html")


@app.post("/cikis")
def logout():
    me = account()
    if me and g.me:  # the session lives in the cookie, so a copy of it must stop working too: every device is signed out
        store.save_key("panel.json", json.dumps({**me, "epoch": me["epoch"] + 1}))
    session.clear()
    return redirect(url_for("login"))


@app.route("/hesap", methods=["GET", "POST"])
def password():
    if request.method == "POST":
        old, new = request.form.get("old", "")[:200], request.form.get("new", "")
        if blocked(request.remote_addr):
            flash("Çok fazla yanlış deneme oldu. 15 dakika sonra yeniden dene.", "bad")
        elif not check_password_hash(g.me["password"], old):
            wrong()
            flash("Şu anki şifren yanlış.", "bad")
        elif not 12 <= len(new) <= 200:
            flash("Yeni şifre en az 12 karakter olmalı.", "bad")
        elif new == old:
            flash("Yeni şifre eskisinden farklı olmalı.", "bad")
        elif new != request.form.get("again"):
            flash("Yeni şifreler birbirini tutmuyor.", "bad")
        else:
            first = g.me["must_change"]
            set_password(g.me["user"], new, False)
            session["epoch"] = account()["epoch"]
            flash("Şifren değişti. Diğer cihazlardaki oturumlar kapandı.", "good")
            return redirect(url_for("settings" if first else "password"))
        return redirect(url_for("password"))
    return render_template("password.html")


@app.route("/iki-adim", methods=["GET", "POST"])
def second():
    """Turns the second step on or off. It is on only after a first right code, so nobody locks themselves out."""
    me, on = g.me, bool(g.me.get("code_key"))
    if request.method == "GET":
        key = None if on else me.get("code_new")
        if not on and not key:
            key = base64.b32encode(secrets.token_bytes(20)).decode()
            store.save_key("panel.json", json.dumps({**me, "code_new": key}))
        site = quote("Mağaza paneli")
        link = key and f"otpauth://totp/{site}:{quote(me['user'])}?secret={key}&issuer={site}"
        return render_template("second.html", on=on, key=key, link=link, left=len(me.get("spare", [])))
    code = "".join(request.form.get("code", "").split())
    if blocked(request.remote_addr):
        flash("Çok fazla yanlış deneme oldu. 15 dakika sonra yeniden dene.", "bad")
    elif not check_password_hash(me["password"], request.form.get("password", "")[:200]):
        wrong()
        flash("Şifren yanlış.", "bad")
    elif on:
        if second_step(me, code):
            kept = {k: v for k, v in account().items() if k not in ("code_key", "code_last", "spare")}
            store.save_key("panel.json", json.dumps(kept))
            flash("İki adımlı giriş kapandı.", "good")
        else:
            wrong()
            flash("Kod yanlış ya da az önce kullanıldı. Yeni kodu bekle.", "bad")
    elif not me.get("code_new") or (step := step_of(me["code_new"], code)) is None:
        wrong()
        flash("Kod tutmadı. Uygulamadaki yeni kodu yaz.", "bad")
    else:
        spare = [secrets.token_hex(5) for _ in range(6)]
        kept = {k: v for k, v in me.items() if k != "code_new"}
        store.save_key("panel.json", json.dumps({**kept, "code_key": me["code_new"], "code_last": step, "epoch": me["epoch"] + 1,
                                                 "spare": [hashlib.sha256(s.encode()).hexdigest() for s in spare]}))
        session["epoch"] = me["epoch"] + 1
        return render_template("second.html", on=True, spare=spare, left=len(spare))
    return redirect(url_for("second"))


# ---------- stores ----------

def has(name):
    return all((store.KEYS / file).exists() for file in KEY_FILES[name])


def explain(error):
    """What to do about it, in the language of the panel."""
    text = str(error)
    if "app.json" in text:
        return "Uygulama kimliği girilmemiş. Ayarlar'dan ekle."
    if "Key missing" in text:
        return "Anahtar girilmemiş. Ayarlar'dan ekle."
    if "was not found in App Store Connect" in text:
        return "Anahtar çalışıyor ama bu kimlikte bir uygulama bulunamadı. Uygulama kimliğini kontrol et."
    if "No Instagram account was shared" in text:
        return "Anahtar çalışıyor ama içinde Instagram hesabı yok. Anahtarı üretirken hesabını da seç."
    if "access token" in text.lower():
        return "Instagram anahtarı kabul edilmedi. Süresi dolmuş ya da iptal edilmiş olabilir, yenisini ekle."
    if "HTTP 401" in text or "invalid_grant" in text:
        return "Anahtar kabul edilmedi. İptal edilmiş ya da yanlış girilmiş olabilir."
    if "HTTP 403" in text:
        return "Anahtar doğru ama yetkisi yetmiyor. Anahtarlar sayfasındaki yetki adımına bak. Yeni verilen yetkinin işlemesi zaman alabilir."
    if "HTTP 404" in text:
        return "Uygulama bulunamadı. Uygulama kimliğini kontrol et."
    return "Mağazaya şu an ulaşılamadı. Birazdan yeniden dene."


def explain_plesk(error):
    text = str(error)
    if "Key missing" in text:
        return "Plesk bilgileri girilmemiş."
    if "HTTP 401" in text:
        return "Plesk kullanıcı adını ya da şifreyi kabul etmedi."
    if "access policy" in text:
        return "Plesk bu sunucunun adresine API erişimi vermiyor. Bunu barındırma firması açabilir."
    if "HTTP 403" in text:
        return "Plesk bu hesaba API izni vermiyor. Barındırma firmasına sor."
    if "HTTP" in text:
        return "Plesk beklenmeyen bir cevap verdi. Birazdan yeniden dene."
    return "Plesk'e ulaşılamadı. Adresi ve port numarasını kontrol et."


def explain_cloudflare(error):
    text = str(error)
    if "Key missing" in text:
        return "Cloudflare anahtarı girilmemiş."
    if "Global API Key" in text:
        return "Bu, hesabın her şeyine yetkili Global API Key. Onun yerine API token oluştur."
    if "not a Cloudflare" in text:
        return "Cloudflare anahtarını eksiksiz yapıştır."
    if "sees no domain" in text:
        return "Anahtar çalışıyor ama hiçbir alan adını görmüyor. Zone için Read yetkisi ver ve tüm alan adlarını seç."
    if "from location" in text:
        return "Anahtar yalnızca başka bir IP adresinden kullanılabiliyor. IP sınırını kaldır ya da bu sunucunun adresini yaz."
    if "10000" in text:
        return "Anahtarın yetkisi yetmiyor. Zone için Read yetkisi olduğunu kontrol et."
    if any(sign in text for sign in ("HTTP 400", "HTTP 401", "HTTP 403")):
        return "Cloudflare anahtarı kabul etmedi. Silinmiş, süresi dolmuş ya da eksik yapıştırılmış olabilir."
    return "Cloudflare'e şu an ulaşılamadı. Birazdan yeniden dene."


def recent(name, read, seconds=60):
    """The stores are asked at most once in this time, however often the page is opened."""
    with _lock:
        value, until = _recent.get(name, (None, 0))
    if time.time() < until:
        return value
    value = read()
    with _lock:
        _recent[name] = (value, time.time() + seconds)
    return value


def signed_in_part(view):
    @wraps(view)
    def shown(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except store.StoreError as error:
            app.logger.warning("store: %s", error)
            return render_template("part_error.html", text=explain(error), detail=str(error))
    return shown


@app.get("/")
def home():
    return render_template("home.html", apple=has("apple") and has("uygulama"), google=has("google") and has("uygulama"))


@app.get("/yorumlar")
def reviews():
    return render_template("reviews.html", apple=has("apple") and has("uygulama"), google=has("google") and has("uygulama"))


@app.get("/veri/apple")
@signed_in_part
def data_apple():
    data = recent("apple", store.ios_status)
    rows = [v | dict(zip(("stage", "text", "tone"), STATES.get(v["state"], (None, v["state"], "wait")))) for v in data["versions"]]
    return render_template("part_apple.html", current=rows[0] if rows else None, older=rows[1:], builds=data["builds"])


@app.get("/veri/google")
@signed_in_part
def data_google():
    tracks = [{"name": TRACKS.get(t["track"], t["track"]), "releases": [
        r | {"text": RELEASES.get(r["status"], r["status"]), "percent": round((r.get("userFraction") or 1) * 100)} for r in t["releases"]]}
        for t in recent("google", store.android_status) if t["releases"]]
    return render_template("part_google.html", tracks=tracks)


@app.get("/veri/yorumlar/<shop>")
@signed_in_part
def data_reviews(shop):
    if shop not in ("ios", "android"):
        abort(404)
    rows = []
    for item in recent("reviews-" + shop, lambda: store.reviews(shop)):
        if shop == "ios":
            rows.append({"stars": item["rating"], "title": item["title"], "text": item["body"], "when": (item["createdDate"] or "")[:10], "answer": None})
            continue
        comments = item.get("comments") or []
        said = next((c["userComment"] for c in comments if "userComment" in c), None)
        if said:
            seconds = int((said.get("lastModified") or {}).get("seconds") or 0)
            rows.append({"stars": said.get("starRating", 0), "title": None, "text": (said.get("text") or "").strip(),
                         "when": time.strftime("%Y-%m-%d", time.gmtime(seconds)) if seconds else "",
                         "answer": next((c["developerComment"].get("text") for c in comments if "developerComment" in c), None)})
    return render_template("part_reviews.html", rows=rows)


# ---------- Instagram ----------

ACCOUNT_ROWS = {"views": "Görüntülenme", "reach": "Erişilen hesap", "accounts_engaged": "Etkileşen hesap", "total_interactions": "Etkileşim", "saves": "Kaydetme",
                "shares": "Paylaşma", "comments": "Yorum", "profile_views": "Profil ziyareti", "website_clicks": "Bağlantı tıklaması"}
POST_ROWS = {"views": "Görüntülenme", "reach": "Erişim", "likes": "Beğeni", "comments": "Yorum", "saved": "Kaydetme", "shares": "Paylaşma"}
KINDS = {"REELS": "Reels", "IMAGE": "Fotoğraf", "VIDEO": "Video", "CAROUSEL_ALBUM": "Kaydırmalı"}


@app.template_filter("count_tr")
def count_tr(value):
    return "–" if value is None else f"{value:,}".replace(",", ".")


@app.get("/instagram")
def instagram_page():
    return render_template("instagram.html", ready=has("instagram"))


@app.get("/veri/instagram/<part>")
@signed_in_part
def data_instagram(part):
    if part == "hesap":
        data = recent("ig-account", instagram.instagram_account, 600)
        now, before = data["now"], data["before"]
        rows = [{"name": text, "now": now[k], "change": round((now[k] - before[k]) * 100 / before[k]) if before.get(k) else None}
                for k, text in ACCOUNT_ROWS.items() if now.get(k) is not None]
        return render_template("part_instagram_account.html", profile=data["profile"], rows=rows, left=data["token_days_left"])
    if part != "gonderiler":
        abort(404)
    posts = []
    for post in recent("ig-posts", instagram.instagram_posts, 600)["posts"]:
        n = post["insights"]
        rows = [(text, count_tr(n[k])) for k, text in POST_ROWS.items() if n.get(k) is not None]
        if n.get("avg_watch_seconds") is not None:
            rows.append(("Ortalama izleme", f"{n['avg_watch_seconds']:.1f} sn".replace(".", ",")))
        if n.get("reels_skip_rate") is not None:
            rows.append(("İlk 3 saniyede geçen", f"%{n['reels_skip_rate']:.0f}"))
        kind = "REELS" if post.get("media_product_type") == "REELS" else post.get("media_type")
        posts.append(post | {"rows": rows, "kind": KINDS.get(kind, kind)})
    return render_template("part_instagram_posts.html", posts=posts)


def keep_notes():
    """Once a day; this also keeps the token renewed when nobody opens the panel."""
    while True:
        try:
            if has("instagram") and instagram.note_today():
                app.logger.warning("instagram: noted today's numbers")
        except store.StoreError as error:
            app.logger.warning("instagram: %s", error)
        except Exception as error:
            app.logger.warning("instagram: %s", type(error).__name__)
        time.sleep(3600)


# ---------- keys ----------

def known():
    """What may be shown about the stored keys. The secrets themselves never leave the server."""
    read = lambda name: json.loads(store.key(name))
    shown = {name: has(name) for name in KEY_FILES}
    return shown | {"ids": read("app.json") if shown["uygulama"] else {}, "key_id": read("apple.json")["key_id"] if shown["apple"] else None,
                    "email": read("google.json")["client_email"] if shown["google"] else None,
                    "plesk_login": {k: v for k, v in read("plesk.json").items() if k != "password"} if shown["plesk"] else {}}


def test(name):
    if name == "apple":
        store.app_id()
    elif name == "google":
        store.android_status()
    elif name == "codemagic":
        store.codemagic("GET", "/apps")
    elif name == "github":
        store.github("GET", "/user")
    elif name == "instagram":
        instagram.profile()
    elif name == "plesk":
        plesk.plesk_sites()
    elif name == "cloudflare":
        cloudflare.cloudflare_domains()


def given(field):
    """A key arrives as a file or as pasted text."""
    file = request.files.get("file")
    text = file.read(100_000).decode("utf-8", "replace") if file and file.filename else request.form.get(field, "")
    return text.strip() + "\n"


@app.get("/ayarlar")
def settings():
    return render_template("settings.html", **known())


@app.get("/anahtarlar")
def guide():
    return render_template("guide.html", **known())


@app.post("/ayarlar/<name>")
def save(name):
    if name not in KEY_FILES:
        abort(404)
    form = request.form
    back = redirect(url_for("settings", _anchor=name))
    if name == "plesk":
        return save_plesk(form, back)
    if name == "cloudflare":
        return save_cloudflare(form, back)
    try:
        if name == "uygulama":
            store.save_app(form.get("ios", "").strip(), form.get("android", "").strip())
        elif name == "apple":
            store.save_apple(given("text"), form.get("key_id", ""), form.get("issuer_id", ""))
        elif name == "google":
            store.save_google(given("text"))
        elif name == "github":
            store.save_github(form.get("text", ""))
        elif name == "instagram":
            instagram.save_token(form.get("text", ""))
        else:
            store.save_codemagic(form.get("text", ""))
    except store.StoreError:
        flash({"uygulama": "Uygulama kimliği com.ornek.uygulama gibi yazılmalı.",
               "apple": "Kaydedilmedi. .p8 dosyasını, Key ID ve Issuer ID'yi kontrol et.",
               "google": "Kaydedilmedi. Bu, hizmet hesabının JSON anahtar dosyası değil.",
               "codemagic": "Kaydedilmedi. Codemagic anahtarını eksiksiz yapıştır.",
               "github": "Kaydedilmedi. GitHub anahtarı ghp_ ya da github_pat_ ile başlar.",
               "instagram": "Kaydedilmedi. Instagram anahtarını eksiksiz yapıştır."}[name], "bad")
        return back
    forget()
    app.logger.warning("key saved: %s", name)
    if name == "uygulama":
        flash("Uygulama kimliği kaydedildi.", "good")
        return back
    return check(name, "Kaydedildi. ")


def save_plesk(form, back):
    try:
        plesk.save_login(form.get("url", "")[:300], form.get("user", ""), form.get("password", ""))
        text, tone = "Kaydedildi. Bağlantı çalışıyor.", "good"
    except store.StoreError as error:
        app.logger.warning("plesk: %s", error)
        if str(error).startswith("GET "):
            text = ("Kaydedilmedi. " if "HTTP 401" in str(error) else "Kaydedildi ama bağlanılamadı. ") + explain_plesk(error)
        else:
            text = "Kaydedilmedi. Adres https://plesk.ornek.com:8443 gibi olmalı, kullanıcı adı ve şifre boş kalmamalı."
        tone = "bad"
    forget()
    flash(text, tone)
    return back


def save_cloudflare(form, back):
    try:
        cloudflare.save_token(form.get("text", ""))
        flash("Kaydedildi. Bağlantı çalışıyor.", "good")
    except store.StoreError as error:
        app.logger.warning("cloudflare: %s", error)
        flash("Kaydedilmedi. " + explain_cloudflare(error), "bad")
    forget()
    return back


@app.post("/ayarlar/<name>/dene")
def check(name, before=""):
    if name not in ("apple", "google", "codemagic", "github", "instagram", "plesk", "cloudflare"):
        abort(404)
    try:
        test(name)
        flash(before + "Bağlantı çalışıyor.", "good")
    except store.StoreError as error:
        app.logger.warning("%s: %s", name, error)
        flash(before + {"plesk": explain_plesk, "cloudflare": explain_cloudflare}.get(name, explain)(error), "bad")
    return redirect(url_for("settings", _anchor=name))


@app.post("/ayarlar/<name>/sil")
def remove(name):
    if name not in ("apple", "google", "codemagic", "github", "instagram", "plesk", "cloudflare"):
        abort(404)
    for file in KEY_FILES[name]:
        (store.KEYS / file).unlink(missing_ok=True)
    forget()
    app.logger.warning("key removed: %s", name)
    flash("Plesk bilgileri bu sunucudan silindi." if name == "plesk" else "Anahtar bu sunucudan silindi. Aldığın sayfadan da iptal et.", "good")
    return redirect(url_for("settings", _anchor=name))


def forget():
    store._cache.clear()
    with _lock:
        _recent.clear()


@app.errorhandler(503)
def no_account(_):
    return "Hesap yok. Sunucuda çalıştır: python panel.py user ADIN", 503


@app.errorhandler(404)
def missing(_):
    return render_template("message.html", title="Böyle bir sayfa yok"), 404


@app.errorhandler(413)
def too_large(_):
    return "Dosya bir anahtar için fazla büyük.", 413


def under_base(inner):
    """Serves the panel below BASE_PATH, for a proxy that passes the whole path on."""
    def outer(environ, start):
        # Read on every request, before the session is opened, so that a new account works without a restart.
        app.secret_key = (account() or {}).get("secret")
        path = environ.get("PATH_INFO", "")
        if BASE and path == BASE:
            start("308 Permanent Redirect", [("Location", BASE + "/")])
            return [b""]
        if not path.startswith(BASE + "/"):
            start("404 Not Found", [("Content-Type", "text/plain")])
            return [b"Not found"]
        return inner(environ | {"SCRIPT_NAME": BASE, "PATH_INFO": path[len(BASE):]}, start)
    return outer


app.config.update(SESSION_COOKIE_NAME="store_panel", SESSION_COOKIE_SECURE=HTTPS, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_PATH=BASE or "/", PERMANENT_SESSION_LIFETIME=14 * 86400, MAX_CONTENT_LENGTH=200_000, SEND_FILE_MAX_AGE_DEFAULT=3600)
app.wsgi_app = under_base(app.wsgi_app)
if PROXIES:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=PROXIES, x_proto=PROXIES, x_host=0, x_prefix=0)


# Waitress drops X-Forwarded-For by default; without it every visitor would share one sign-in block.
SERVER = {"threads": 6, "ident": None, "clear_untrusted_proxy_headers": not PROXIES}


if __name__ == "__main__":
    if sys.argv[1:2] == ["user"] and len(sys.argv) == 3:
        first = "-".join(secrets.token_hex(2) for _ in range(4))
        set_password(sys.argv[2], first, True)
        print(f"User: {sys.argv[2]}\nFirst password: {first}\nThe panel asks for a new one at the first sign-in.")
    elif len(sys.argv) > 1:
        sys.exit(__doc__)
    else:
        from waitress import serve
        Thread(target=keep_notes, daemon=True).start()
        serve(app, listen="0.0.0.0:8000", **SERVER)
