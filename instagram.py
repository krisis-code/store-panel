#!/usr/bin/env python3
"""The owner's own Instagram account through Meta's official API. It only reads: nothing here can post, delete or answer.

As an MCP server (stdio):  instagram.py
From a shell:              instagram.py call TOOL '{"json": "arguments"}'
The access token is entered in the panel. Meta has two kinds, and both work here:
- "Unified login", the only one for apps made since autumn 2026: starts with EA, belongs to a business portfolio, lives as long as its configuration says.
- "Instagram login", for older apps: lives 60 days and is renewed by itself.
"""
import json, re, time, urllib.parse
from pathlib import Path
import requests
import store
from store import StoreError, tool

GRAPH, UNIFIED = "https://graph.instagram.com", "https://graph.facebook.com"
VERSION = "v27.0"
DAY = 86400
RENEW_AFTER, LIFETIME, KEEP_DAYS = 7 * DAY, 60 * DAY, 400
FIELDS = "id,caption,media_type,media_product_type,permalink,timestamp,like_count,comments_count"
ACCOUNT = ["views", "reach", "accounts_engaged", "total_interactions", "likes", "comments", "saves", "shares", "reposts", "profile_views", "website_clicks"]
FEED = ["views", "reach", "likes", "comments", "saved", "shares", "reposts", "total_interactions"]
EXTRA = {"REELS": ["ig_reels_avg_watch_time", "ig_reels_video_view_total_time", "reels_skip_rate"], "FEED": ["follows", "profile_visits"]}


# ---------- token and requests ----------

def save_token(text):
    text = text.strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{50,4000}", text):
        raise StoreError("This is not an Instagram access token")
    now = int(time.time())
    store.save_key("instagram.json", json.dumps({"token": text, "renewed": now, "expires": now + LIFETIME}))


def unified(text):
    return text.startswith("EA")


def token():
    data, now = json.loads(store.key("instagram.json")), int(time.time())
    if unified(data["token"]):
        return data["token"]
    if now - data["renewed"] > RENEW_AFTER and now - data.get("tried", 0) > 3600:
        try:
            new = store.send("GET", GRAPH + "/refresh_access_token", params={"grant_type": "ig_refresh_token", "access_token": data["token"]})
            data = {"token": new["access_token"], "renewed": now, "expires": now + int(new.get("expires_in", LIFETIME))}
        except (StoreError, KeyError):  # the old one still works until it expires
            data["tried"] = now
        store.save_key("instagram.json", json.dumps(data))
    return data["token"]


def days_left():
    """None for a unified token: Meta does not say when it ends, and with "Never" it does not."""
    data = json.loads(store.key("instagram.json"))
    return None if unified(data["token"]) else max(0, int((data["expires"] - time.time()) // DAY))


def ask(path, **params):
    secret = token()
    return store.send("GET", f"{UNIFIED if unified(secret) else GRAPH}/{VERSION}/{path}", headers={"Authorization": "Bearer " + secret}, params=params)


def account():
    """The path of the account. A unified token stands for the business, so /me is not the Instagram account there."""
    if not unified(token()):
        return "me"
    shared = ask("me/assigned_instagram_accounts", fields="id,username").get("data") or []
    if not shared:
        raise StoreError("No Instagram account was shared with this access token")
    return shared[0]["id"]


def refused(error):
    """The token itself is the problem, so asking again in another way is pointless."""
    return "access token" in str(error).lower() or "HTTP 401" in str(error)


def value(item):
    if "total_value" in item:
        return item["total_value"].get("value")
    return (item.get("values") or [{}])[-1].get("value")


def metrics(path, names, **params):
    """One metric that an account or post does not support makes Meta refuse the whole question; then each is asked alone."""
    try:
        return {i["name"]: value(i) for i in ask(path, metric=",".join(names), **params).get("data", [])}
    except StoreError as error:
        if refused(error) or "HTTP 400" not in str(error):
            raise
    found, last = {}, None
    for name in names:
        try:
            found |= {i["name"]: value(i) for i in ask(path, metric=name, **params).get("data", [])}
        except StoreError as error:
            if refused(error):
                raise
            last = error
    if last and not found:
        raise last
    return found


def number(value, low, high, name):
    if isinstance(value, bool) or value != int(value) or not low <= value <= high:
        raise StoreError(f"{name} must be a whole number from {low} to {high}")
    return int(value)


def post_id(value):
    if not re.fullmatch(r"\d{5,30}", value):
        raise StoreError("A post id is a number, from instagram_posts")
    return value


def profile():
    path = account()
    fields = "username,name,followers_count,follows_count,media_count"
    data = ask(path, fields="user_id,account_type," + fields if path == "me" else fields)
    data = data["data"][0] if isinstance(data.get("data"), list) else data
    data = data if path == "me" else data | {"user_id": path}
    return {k: data.get(k) for k in ("user_id", "username", "name", "account_type", "followers_count", "follows_count", "media_count")}


def with_insights(post):
    names = FEED + EXTRA.get(post.get("media_product_type"), [])
    try:
        numbers = metrics(f"{post['id']}/insights", names)
    except StoreError as error:
        if refused(error) or "HTTP 400" not in str(error):
            raise
        return post | {"insights": {}, "note": f"no insights: {error}"}
    for old, new in (("ig_reels_avg_watch_time", "avg_watch_seconds"), ("ig_reels_video_view_total_time", "total_watch_seconds")):
        if numbers.get(old) is not None:  # Meta counts in milliseconds
            numbers[new] = round(numbers.pop(old) / 1000, 1)
    return post | {"insights": numbers}


# ---------- tools ----------

@tool("The account: followers, and totals of the last days next to the same number of days before. Meta's numbers can be up to 48 hours late.",
      days=("number", "1 to 30, normally 28"))
def instagram_account(days=28):
    days, now = number(days, 1, 30, "days"), int(time.time())
    who = profile()

    def total(until):
        since = until - days * DAY
        return metrics(f"{who['user_id']}/insights", ACCOUNT, period="day", metric_type="total_value", since=since, until=until)
    return {"profile": who, "days": days, "now": total(now), "before": total(now - days * DAY), "token_days_left": days_left()}


@tool("Posts and reels, newest first, each with views, reach, saves, shares and for reels the watch time and 3-second skip rate.",
      limit=("number", "1 to 50, normally 25"), after=("string", "'next' of the previous answer, for older posts"))
def instagram_posts(limit=25, after=""):
    params = {"after": after} if after else {}
    page = ask(account() + "/media", fields=FIELDS, limit=number(limit, 1, 50, "limit"), **params)
    paging = page.get("paging") or {}
    # paging.next itself is a full address that holds the token, so only the cursor goes out
    return {"posts": [with_insights(p) for p in page.get("data", [])],
            "next": (paging.get("cursors") or {}).get("after") if paging.get("next") else None}


@tool("Who the followers and the people reached are: age, gender, city, country, and when followers are online. Needs at least 100 followers.")
def instagram_audience():
    who, result = profile()["user_id"], {}
    for name in ("follower_demographics", "reached_audience_demographics"):
        result[name] = {}
        for part in ("age", "gender", "city", "country"):
            try:
                data = ask(f"{who}/insights", metric=name, period="lifetime", timeframe="this_month", metric_type="total_value", breakdown=part).get("data", [])
                rows = [r for d in data for b in (d.get("total_value") or {}).get("breakdowns", []) for r in b.get("results", [])]
                result[name][part] = {" ".join(r["dimension_values"]): r["value"] for r in sorted(rows, key=lambda r: -r["value"])}
            except StoreError as error:
                if refused(error):
                    raise
                result[name][part] = f"not available: {error}"
    try:
        data = ask(f"{who}/insights", metric="online_followers", period="lifetime").get("data", [])
        result["online_followers"] = [{"day": v.get("end_time"), "hours": v["value"]} for d in data for v in d.get("values", []) if v.get("value")]
    except StoreError as error:
        result["online_followers"] = f"not available: {error}"
    return result


@tool("Saves the video or pictures of one post to a folder on this server, to look at them. Meta gives no file for videos with licensed music.",
      post=("string!", "Post id"), folder=("string!", "Full path of an existing folder"))
def instagram_download(post, folder):
    target = Path(folder)
    if not target.is_absolute() or not target.is_dir():
        raise StoreError("folder must be the full path of an existing folder")
    item = ask(post_id(post), fields="id,media_type,media_url,permalink,children{id,media_type,media_url}")
    parts = (item.get("children") or {}).get("data") or [item]
    files, absent = [], []
    for part in parts:
        if not part.get("media_url"):
            absent.append(part["id"])
            continue
        files.append(fetch(part["media_url"], target / f"{post_id(part['id'])}.{'mp4' if part['media_type'] == 'VIDEO' else 'jpg'}"))
    return {"files": files, "no_file_from_meta": absent, "permalink": item.get("permalink")}


def fetch(url, target, most=1 << 30):
    address = urllib.parse.urlsplit(url)
    if address.scheme != "https" or not re.search(r"(^|\.)(cdninstagram\.com|fbcdn\.net)$", address.hostname or ""):
        raise StoreError("Meta gave an unexpected file address")
    if target.exists():
        return str(target)
    part, size = target.with_name(target.name + ".part"), 0
    try:
        with requests.get(url, stream=True, timeout=120, allow_redirects=False) as answer:  # the address is signed; no token goes along
            if answer.status_code != 200:
                raise StoreError(f"Download failed: HTTP {answer.status_code}")
            with open(part, "wb") as out:
                for block in answer.iter_content(1 << 20):
                    size += out.write(block)
                    if size > most:
                        raise StoreError("The file is larger than 1 GB")
        part.replace(target)
    except requests.RequestException as error:
        raise StoreError(f"Download failed: {type(error).__name__}") from None
    finally:
        part.unlink(missing_ok=True)
    return str(target)


# ---------- a note for every day ----------

def notes():
    path = store.KEYS / "instagram-history.json"
    return json.loads(path.read_text()) if path.exists() else {}


def note_today():
    """Meta does not tell how a post or the follower count grew, so the panel writes it down once a day."""
    today = time.strftime("%Y-%m-%d", time.gmtime())
    days = notes()
    if today in days:
        return False
    who = profile()
    posts = {p["id"]: {k: v for k, v in p["insights"].items() if v is not None} for p in instagram_posts(50)["posts"]}
    days[today] = {"user": who["username"], "followers": who["followers_count"], "posts": posts}
    store.save_key("instagram-history.json", json.dumps({d: days[d] for d in sorted(days)[-KEEP_DAYS:]}))
    return True


@tool("Daily notes the panel has kept since the account was connected: followers per day, or with a post id how that post grew.",
      post=("string", "Post id; without it the followers"))
def instagram_history(post=""):
    if post:
        post_id(post)
        return {d: n["posts"][post] for d, n in notes().items() if post in n["posts"]}
    return {d: {"user": n["user"], "followers": n["followers"]} for d, n in notes().items()}


if __name__ == "__main__":
    store.main("instagram", __doc__)
