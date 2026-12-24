#!/usr/bin/env python3
"""Store Panel: App Store Connect, Google Play, Codemagic and GitHub through their official APIs.

As an MCP server (stdio):  store.py
From a shell:              store.py call TOOL '{"json": "arguments"}'
Keys:                      store.py keys     (asks for them once, keeps them in KEYS, root only)
Git sign-in to GitHub:     git config --global credential.https://github.com.helper "!STORE_KEYS=... python3 /path/store.py git-credential"
"""
import getpass, json, os, re, sys, time, urllib.parse
from pathlib import Path
import jwt, requests

KEYS = Path(os.environ.get("STORE_KEYS", Path.home() / ".store-panel"))
APPLE = "https://api.appstoreconnect.apple.com"
PLAY = "https://androidpublisher.googleapis.com"
CODEMAGIC = "https://api.codemagic.io"
GITHUB = "https://api.github.com"
EDITABLE = {"PREPARE_FOR_SUBMISSION", "DEVELOPER_REJECTED", "REJECTED", "METADATA_REJECTED", "INVALID_BINARY"}
CHANGES = ("POST", "PUT", "PATCH", "DELETE")
TOOLS, _cache = {}, {}
NAME = "store-panel"


class StoreError(Exception):
    pass


# ---------- keys and requests ----------

def key(name):
    path = KEYS / name
    if not path.exists():
        raise StoreError(f"Key missing: {name}. Run: python3 {Path(__file__).resolve()} keys")
    if path.stat().st_mode & 0o077:
        raise StoreError(f"{path} can be read by others; run chmod 600 on it")
    return path.read_text().strip()


def save_key(name, text):
    """Readable only for the owner of the key folder, whoever runs this."""
    KEYS.mkdir(mode=0o700, parents=True, exist_ok=True)
    new = KEYS / f".{name}.new"
    with open(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as out:
        if os.geteuid() == 0:
            os.fchown(out.fileno(), KEYS.stat().st_uid, KEYS.stat().st_gid)
        out.write(text)
    new.replace(KEYS / name)
    _cache.clear()


def save_apple(text, key_id, issuer_id):
    key_id, issuer_id = key_id.strip(), issuer_id.strip()
    try:
        jwt.encode({}, text, algorithm="ES256")
    except Exception:
        raise StoreError("This is not an App Store Connect .p8 key") from None
    if not re.fullmatch(r"[A-Z0-9]{8,14}", key_id) or not re.fullmatch(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", issuer_id):
        raise StoreError("Key ID or Issuer ID does not look right")
    save_key("apple.p8", text)
    save_key("apple.json", json.dumps({"key_id": key_id, "issuer_id": issuer_id}))


def save_google(text):
    try:
        data = json.loads(text)
        assert data["type"] == "service_account" and "@" in data["client_email"]
        jwt.encode({}, data["private_key"], algorithm="RS256")
    except Exception:
        raise StoreError("This is not the JSON key of a Google service account") from None
    save_key("google.json", text)


def save_codemagic(text):
    if not re.fullmatch(r"[\x21-\x7e]{10,300}", text.strip()):
        raise StoreError("This is not a Codemagic API token")
    save_key("codemagic.token", text.strip())


def save_github(text):
    if not re.fullmatch(r"(ghp_|github_pat_)[A-Za-z0-9_]{20,250}", text.strip()):
        raise StoreError("This is not a GitHub personal access token (ghp_... or github_pat_...)")
    save_key("github.token", text.strip())


def save_app(ios, android):
    if not all(re.fullmatch(r"[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)+", name) for name in (ios, android)):
        raise StoreError("An app id looks like com.example.app")
    save_key("app.json", json.dumps({"ios": ios, "android": android}))


def app(platform):
    return json.loads(key("app.json"))[platform]


def cached(name, seconds, make):
    value, until = _cache.get(name, (None, 0))
    if time.time() > until:
        value = make()
        _cache[name] = (value, time.time() + seconds)
    return value


def apple_token():
    ids, now = json.loads(key("apple.json")), int(time.time())
    return jwt.encode({"iss": ids["issuer_id"], "iat": now, "exp": now + 1100, "aud": "appstoreconnect-v1"},
                      key("apple.p8"), algorithm="ES256", headers={"kid": ids["key_id"], "typ": "JWT"})


def play_token():
    account, now = json.loads(key("google.json")), int(time.time())
    claim = jwt.encode({"iss": account["client_email"], "scope": "https://www.googleapis.com/auth/androidpublisher",
                        "aud": "https://oauth2.googleapis.com/token", "iat": now, "exp": now + 3600},
                       account["private_key"], algorithm="RS256")
    answer = send("POST", "https://oauth2.googleapis.com/token",
                  data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": claim})
    return answer["access_token"]


def send(method, url, **options):
    # Only reading is repeated by itself: a repeated write could publish something twice.
    for attempt in range(3 if method == "GET" else 1):
        try:
            answer = requests.request(method, url, timeout=options.pop("timeout", 60), allow_redirects=False, **options)
        except requests.RequestException as error:
            if method == "GET" and attempt < 2:
                time.sleep(2 ** attempt)
                continue
            raise StoreError(f"{method} {urllib.parse.urlsplit(url).netloc}: {type(error).__name__}") from None
        if method == "GET" and attempt < 2 and answer.status_code in (429, 500, 502, 503, 504):
            time.sleep(2 ** attempt)
            continue
        break
    if not 200 <= answer.status_code < 300:
        raise StoreError(f"{method} {urllib.parse.urlsplit(url).path}: HTTP {answer.status_code}: {reason(answer)}")
    return answer.json() if answer.content and "json" in answer.headers.get("Content-Type", "") else {}


def reason(answer):
    try:
        body = answer.json()
        if "errors" in body:
            return "; ".join(f"{e.get('code')}: {e.get('detail') or e.get('title') or e.get('message')}" for e in body["errors"])[:1500]
        error = body.get("error")
        return str(error.get("message") if isinstance(error, dict) else body.get("error_description") or error or body)[:1500]
    except (ValueError, AttributeError):
        return answer.text[:300]


def api_path(path):
    """A path that comes from a tool call must stay inside the API it is meant for."""
    if not re.fullmatch(r"/[A-Za-z0-9_\-./%?&=@,:+]*", path) or ".." in path or "%2e" in path.lower() or path.startswith("//"):
        raise StoreError("path looks like /domains or /domains/12?name=value, without the address in front")
    return path


def apple(method, path, body=None, **params):
    headers = {"Authorization": "Bearer " + cached("apple", 900, apple_token)}
    return send(method, APPLE + path, headers=headers, params=params or None, **({"json": {"data": body}} if body else {}))


def play(method, path, body=None, upload=None, kind=None, **params):
    headers = {"Authorization": "Bearer " + cached("play", 3000, play_token)}
    base = f"{PLAY}{'/upload' if upload else ''}/androidpublisher/v3/applications/{app('android')}{path}"
    if not upload:
        return send(method, base, headers=headers, params=params or None, **({"json": body} if body is not None else {}))
    with open(upload, "rb") as data:
        return send(method, base, headers=headers | {"Content-Type": kind}, params={"uploadType": "media"}, data=data, timeout=900)


def codemagic(method, path, body=None):
    return send(method, CODEMAGIC + path, headers={"x-auth-token": key("codemagic.token")}, **({"json": body} if body else {}))


def github(method, path, **params):
    headers = {"Authorization": "Bearer " + key("github.token"), "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    return send(method, GITHUB + path, headers=headers, params=params or None)


def git_credential(action, lines):
    """Git's credential helper protocol: answers only 'get' for https://github.com, and never prints anything else."""
    asked = dict(line.split("=", 1) for line in lines if "=" in line)
    if action != "get" or asked.get("protocol") != "https" or asked.get("host") != "github.com":
        return ""
    try:
        token = key("github.token")
    except StoreError:
        return ""
    return f"username=x-access-token\npassword={token}\n"


def ref(kind, identity):
    return {"data": {"type": kind, "id": identity}}


# ---------- tools ----------

def tool(description, publishes=False, **properties):
    """A trailing ! on a type marks a required argument. Tools that others can see the result of need confirm=true."""
    def register(function):
        required = [n for n, (kind, _) in properties.items() if kind.endswith("!")]
        schema = {n: {"type": kind.rstrip("!"), "description": text} for n, (kind, text) in properties.items()}
        for value in schema.values():
            if value["type"] == "array":
                value["items"] = {"type": "string"}
        if publishes:
            schema["confirm"] = {"type": "boolean", "description": "True only after the owner approved exactly this action"}
        TOOLS[function.__name__] = dict(run=function, description=description, publishes=publishes, schema={
            "type": "object", "properties": schema, "required": required, "additionalProperties": False})
        return function
    return register


def run(name, arguments):
    if name not in TOOLS:
        raise StoreError(f"Unknown tool {name}")
    item, arguments = TOOLS[name], dict(arguments or {})
    properties = item["schema"]["properties"]
    if unknown := set(arguments) - set(properties):
        raise StoreError(f"Unknown arguments: {', '.join(sorted(unknown))}")
    if missing := [n for n in item["schema"]["required"] if arguments.get(n) in (None, "", [], {})]:
        raise StoreError(f"Missing arguments: {', '.join(missing)}")
    types = {"string": str, "array": list, "object": dict, "number": (int, float), "boolean": bool}
    for name_, value in arguments.items():
        if not isinstance(value, types[properties[name_]["type"]]):
            raise StoreError(f"{name_} must be of type {properties[name_]['type']}")
    if item["publishes"] and arguments.pop("confirm", False) is not True:
        raise StoreError("Nothing was sent: this is visible outside and needs confirm=true after the owner's approval")
    return item["run"](**arguments)


def app_id():
    def find():
        bundle = app("ios")
        apps = apple("GET", "/v1/apps", **{"filter[bundleId]": bundle})["data"]
        exact = [a["id"] for a in apps if a["attributes"]["bundleId"] == bundle]
        if not exact:
            raise StoreError(f"{bundle} was not found in App Store Connect; the key may not have access to it")
        return exact[0]
    return cached("app", 86400, find)


def state(version):
    return version["attributes"].get("appVersionState") or version["attributes"].get("appStoreState")


def versions(limit=5):
    return apple("GET", f"/v1/apps/{app_id()}/appStoreVersions", **{"filter[platform]": "IOS", "limit": limit})["data"]


def version(number, editable=True):
    found = next((v for v in versions(50) if v["attributes"]["versionString"] == number), None)
    if not found:
        raise StoreError(f"App Store version {number} does not exist")
    if editable and state(found) not in EDITABLE:
        raise StoreError(f"Version {number} cannot be changed now: {state(found)}")
    return found


def localizations(version_id):
    data = apple("GET", f"/v1/appStoreVersions/{version_id}/appStoreVersionLocalizations", limit=50)["data"]
    return {item["attributes"]["locale"]: item["id"] for item in data}


def ios_status():
    builds = apple("GET", "/v1/builds", **{"filter[app]": app_id(), "sort": "-uploadedDate", "limit": 5})["data"]
    return {"versions": [{"version": v["attributes"]["versionString"], "state": state(v)} for v in versions()],
            "builds": [{"number": b["attributes"]["version"], "uploaded": b["attributes"]["uploadedDate"],
                        "state": b["attributes"]["processingState"]} for b in builds]}


def android_status():
    edit = play("POST", "/edits", {})["id"]
    try:
        tracks = play("GET", f"/edits/{edit}/tracks").get("tracks", [])
    finally:
        play("DELETE", f"/edits/{edit}")
    return [{"track": t["track"], "releases": [{k: r.get(k) for k in ("name", "versionCodes", "status", "userFraction")}
                                               for r in t.get("releases", [])]} for t in tracks]


@tool("Versions, builds and review state on both stores. A store without a key is reported, not an error.")
def status():
    result = {}
    for name, read in (("app_store", ios_status), ("google_play", android_status)):
        try:
            result[name] = read()
        except StoreError as error:
            result[name] = f"not available: {error}"
    return result


@tool("Codemagic applications with their workflow and branch names.")
def build_apps():
    return [{"id": a["_id"], "name": a.get("appName"), "branches": a.get("branches"),
             "workflows": {i: w.get("name") for i, w in (a.get("workflows") or {}).items()} or a.get("workflowIds")}
            for a in codemagic("GET", "/apps")["applications"]]


@tool("GitHub repositories the stored token can reach, with their default branch and last push. Git on this server signs in with the same token.")
def github_repos():
    return [{"name": r["full_name"], "private": r["private"], "default_branch": r["default_branch"], "pushed": r["pushed_at"],
             "can_push": (r.get("permissions") or {}).get("push")} for r in github("GET", "/user/repos", per_page="100", sort="pushed")]


@tool("Starts a Codemagic build. A workflow may itself upload to a store, so it needs approval.", publishes=True,
      app_id=("string!", "Application id from build_apps"), workflow=("string!", "Workflow id"), branch=("string!", "Git branch"))
def build_start(app_id, workflow, branch):
    return codemagic("POST", "/builds", {"appId": app_id, "workflowId": workflow, "branch": branch})


@tool("State, steps and files of one Codemagic build.", build=("string!", "Build id"))
def build_status(build):
    data = codemagic("GET", f"/builds/{path_part(build)}")
    data = data.get("build", data)
    return {"status": data.get("status"), "message": data.get("message"), "version": data.get("version"),
            "steps": [{"name": s.get("name"), "status": s.get("status")} for s in data.get("buildActions") or []],
            "files": [{"name": f.get("name"), "type": f.get("type"), "url": f.get("url")} for f in data.get("artefacts") or []]}


@tool("Downloads a file of a Codemagic build, such as the .aab, to this server.",
      url=("string!", "File url from build_status"), to=("string!", "Full path of the new file"))
def build_download(url, to):
    if not url.startswith(CODEMAGIC + "/artifacts/"):
        raise StoreError("Only Codemagic artifact addresses are allowed")
    target, size = Path(to), 0
    if target.exists():
        raise StoreError(f"{to} already exists")
    token = key("codemagic.token")
    answer = requests.get(url, headers={"x-auth-token": token}, stream=True, timeout=300, allow_redirects=False)
    if answer.is_redirect:  # the storage address is signed; it must not receive the token
        answer = requests.get(answer.headers["Location"], stream=True, timeout=300)
    if answer.status_code != 200:
        raise StoreError(f"Download failed: HTTP {answer.status_code}")
    part = target.with_name(target.name + ".part")
    with open(part, "wb") as out:
        for block in answer.iter_content(1 << 20):
            size += out.write(block)
    part.rename(target)
    return {"file": to, "bytes": size}


@tool("Creates or updates the App Store version: what's-new text and the attached build. Does not submit it.",
      version_number=("string!", "For example 1.9.0"), notes=("object", "What's new per locale, e.g. {\"tr\": \"...\"}"),
      build=("string", "Build number to attach"), release=("string", "AFTER_APPROVAL (default) or MANUAL, for a new version"))
def ios_prepare(version_number, notes=None, build=None, release="AFTER_APPROVAL"):
    if release not in ("AFTER_APPROVAL", "MANUAL"):
        raise StoreError("release must be AFTER_APPROVAL or MANUAL")
    existing = next((v for v in versions(50) if v["attributes"]["versionString"] == version_number), None)
    if existing:
        identity, created = version(version_number)["id"], False
    else:
        blocked = [v["attributes"]["versionString"] for v in versions(50) if state(v) in EDITABLE]
        if blocked:
            raise StoreError(f"Version {blocked[0]} is still open for changes; use that number or change it in App Store Connect")
        identity, created = apple("POST", "/v1/appStoreVersions", {
            "type": "appStoreVersions", "relationships": {"app": ref("apps", app_id())},
            "attributes": {"platform": "IOS", "versionString": version_number, "releaseType": release}})["data"]["id"], True
    if notes:
        languages = localizations(identity)
        if unknown := set(notes) - set(languages):
            raise StoreError(f"No such locale: {', '.join(unknown)}. Available: {', '.join(languages)}")
        for locale, text in notes.items():
            apple("PATCH", f"/v1/appStoreVersionLocalizations/{languages[locale]}", {
                "type": "appStoreVersionLocalizations", "id": languages[locale], "attributes": {"whatsNew": text}})
    if build:
        found = apple("GET", "/v1/builds", **{"filter[app]": app_id(), "filter[version]": build,
                                                "filter[preReleaseVersion.version]": version_number})["data"]
        if not found:
            raise StoreError(f"Build {build} of version {version_number} is not in App Store Connect yet")
        if found[0]["attributes"]["processingState"] != "VALID":
            raise StoreError(f"Build {build} is not ready: {found[0]['attributes']['processingState']}")
        apple("PATCH", f"/v1/appStoreVersions/{identity}/relationships/build", {"type": "builds", "id": found[0]["id"]})
    return {"version": version_number, "created": created, "locales": list(localizations(identity)), "build": build}


@tool("Apple's current picture sizes and device groups for screenshots.")
def ios_screenshot_rules():
    return apple("GET", "/v1/appAssetLibraryRefData")["data"]


@tool("Uploads iPhone/iPad screenshots in the given order to a version that is open for changes.",
      version_number=("string!", "Version"), locale=("string!", "For example tr"),
      group=("string!", "Placement group from ios_screenshot_rules"), files=("array!", "PNG or JPG paths in display order"),
      replace=("boolean", "Remove the screenshots that are there now, after the new ones are ready"))
def ios_screenshots(version_number, locale, group, files, replace=False):
    pictures(files)
    languages = localizations(version(version_number)["id"])
    if locale not in languages:
        raise StoreError(f"No such locale: {locale}. Available: {', '.join(languages)}")
    place = f"/v1/appStoreVersionLocalizations/{languages[locale]}/placements"
    only = {"filter[placementType]": "APP_SCREENSHOT", "filter[placementGroup]": group, "limit": 50}
    old = [p["id"] for p in apple("GET", place, **only)["data"]]
    library = apple("GET", f"/v1/apps/{app_id()}/assetLibrary")["data"]["id"]
    images = [upload_image(library, file) for file in files]
    # Nothing is removed before every new picture was accepted by Apple.
    if replace:
        for identity in old:
            apple("DELETE", f"/v1/appAssetLibraryPlacements/{identity}")
    for image in images:
        apple("POST", "/v1/appAssetLibraryPlacements", {
            "type": "appAssetLibraryPlacements", "attributes": {"placementType": "APP_SCREENSHOT", "placementGroup": group},
            "relationships": {"image": ref("appAssetLibraryImages", image),
                              "appStoreVersionLocalization": ref("appStoreVersionLocalizations", languages[locale])}})
    now = apple("GET", place, **only, sort="placementGroupPosition")["data"]
    return {"uploaded": len(images), "removed": len(old) if replace else 0, "now": len(now)}


def pictures(files):
    for file in files:
        if not Path(file).is_file() or Path(file).suffix.lower() not in (".png", ".jpg", ".jpeg"):
            raise StoreError(f"Not a PNG or JPG file: {file}")


def upload_image(library, file):
    data = Path(file).read_bytes()
    made = apple("POST", "/v1/appAssetLibraryImages", {
        "type": "appAssetLibraryImages", "relationships": {"assetLibrary": ref("appAssetLibraries", library)},
        "attributes": {"fileName": Path(file).name, "fileSize": len(data), "category": "APP_SCREENSHOTS_AND_PREVIEWS"}})["data"]
    for part in made["attributes"]["uploadOperations"]:
        send(part["method"], part["url"], data=data[part["offset"]:part["offset"] + part["length"]],
             headers={h["name"]: h["value"] for h in part["requestHeaders"]}, timeout=300)
    path = f"/v1/appAssetLibraryImages/{made['id']}"
    apple("PATCH", path, {"type": "appAssetLibraryImages", "id": made["id"], "attributes": {"uploaded": True}})
    for _ in range(60):
        now = apple("GET", path)["data"]["attributes"]
        if now["state"] == "FAILED":
            raise StoreError(f"Apple refused {Path(file).name}: {now.get('stateDetails')}")
        if now["state"] not in ("AWAITING_UPLOAD", "UPLOAD_COMPLETE"):
            return made["id"]
        time.sleep(3)
    raise StoreError(f"Apple is still processing {Path(file).name}; nothing was removed")


@tool("Sends an App Store version to Apple's review.", publishes=True, version_number=("string!", "Version"))
def ios_submit(version_number):
    identity = version(version_number)["id"]
    if not apple("GET", f"/v1/appStoreVersions/{identity}/build").get("data"):
        raise StoreError("No build is attached to this version")
    open_ = apple("GET", "/v1/reviewSubmissions", **{"filter[app]": app_id(), "filter[platform]": "IOS",
                                                       "filter[state]": "READY_FOR_REVIEW,UNRESOLVED_ISSUES"})["data"]
    submission = open_[0]["id"] if open_ else apple("POST", "/v1/reviewSubmissions", {
        "type": "reviewSubmissions", "attributes": {"platform": "IOS"}, "relationships": {"app": ref("apps", app_id())}})["data"]["id"]
    items = apple("GET", f"/v1/reviewSubmissions/{submission}/items", include="appStoreVersion")["data"]
    there = {((i.get("relationships", {}).get("appStoreVersion") or {}).get("data") or {}).get("id") for i in items}
    if identity not in there:
        apple("POST", "/v1/reviewSubmissionItems", {"type": "reviewSubmissionItems", "relationships": {
            "reviewSubmission": ref("reviewSubmissions", submission), "appStoreVersion": ref("appStoreVersions", identity)}})
    apple("PATCH", f"/v1/reviewSubmissions/{submission}", {
        "type": "reviewSubmissions", "id": submission, "attributes": {"submitted": True}})
    return {"submitted": version_number, "state": state(version(version_number, editable=False))}


@tool("Publishes an approved App Store version that waits for a manual release.", publishes=True, version_number=("string!", "Version"))
def ios_release(version_number):
    found = version(version_number, editable=False)
    if state(found) != "PENDING_DEVELOPER_RELEASE":
        raise StoreError(f"Version {version_number} is not waiting for release: {state(found)}")
    apple("POST", "/v1/appStoreVersionReleaseRequests", {
        "type": "appStoreVersionReleaseRequests", "relationships": {"appStoreVersion": ref("appStoreVersions", found["id"])}})
    return {"released": version_number}


def play_edit(change):
    """All changes of one call go live together, or not at all."""
    edit = play("POST", "/edits", {})["id"]
    try:
        result = change(f"/edits/{edit}")
        play("POST", f"/edits/{edit}:commit")
    except BaseException:
        try:
            play("DELETE", f"/edits/{edit}")
        except StoreError:
            pass
        raise
    return result


@tool("Puts an Android version on a Google Play track: a new .aab file or a version code that was uploaded before.", publishes=True,
      track=("string!", "production, beta, alpha, qa or a closed track"), aab=("string", "Path of the .aab file"),
      version_code=("string", "Already uploaded version code, instead of aab"), notes=("object", "What's new per language, e.g. {\"tr-TR\": \"...\"}"),
      percent=("number", "Part of the users for a staged release, below 100"))
def android_release(track, aab=None, version_code=None, notes=None, percent=100):
    if bool(aab) == bool(version_code):
        raise StoreError("Give either aab or version_code")
    if aab and not (Path(aab).is_file() and aab.endswith(".aab")):
        raise StoreError(f"Not an .aab file: {aab}")
    if not 0 < percent <= 100:
        raise StoreError("percent must be above 0 and at most 100")
    if long := [l for l, t in (notes or {}).items() if len(t) > 500]:
        raise StoreError(f"Google Play allows 500 characters of release notes; too long: {', '.join(long)}")

    def change(edit):
        code = version_code or str(play("POST", f"{edit}/bundles", upload=aab, kind="application/octet-stream")["versionCode"])
        release = {"versionCodes": [code], "status": "completed" if percent == 100 else "inProgress"}
        if percent < 100:
            release["userFraction"] = percent / 100
        if notes:
            release["releaseNotes"] = [{"language": l, "text": t} for l, t in notes.items()]
        releases = [release]
        if percent < 100:  # a staged release stands beside the version the other users keep
            now = play("GET", f"{edit}/tracks/{path_part(track)}").get("releases", [])
            releases += [r for r in now if r.get("status") == "completed" and code not in r.get("versionCodes", [])]
        play("PUT", f"{edit}/tracks/{path_part(track)}", {"track": track, "releases": releases})
        return {"track": track, "version_code": code, "percent": percent}
    return play_edit(change)


@tool("Changes the Google Play page: texts and/or phone screenshots of one language.", publishes=True,
      language=("string!", "For example tr-TR"), title=("string", "Up to 30 characters"), short=("string", "Up to 80 characters"),
      full=("string", "Up to 4000 characters"), screenshots=("array", "PNG or JPG paths; they replace the phone screenshots"))
def android_listing(language, title=None, short=None, full=None, screenshots=None):
    texts = {"title": (title, 30), "shortDescription": (short, 80), "fullDescription": (full, 4000)}
    if long := [n for n, (t, most) in texts.items() if t and len(t) > most]:
        raise StoreError(f"Too long for Google Play: {', '.join(long)}")
    body = {n: t for n, (t, _) in texts.items() if t}
    if not body and not screenshots:
        raise StoreError("Nothing to change")
    pictures(screenshots or [])
    if screenshots and not 2 <= len(screenshots) <= 8:
        raise StoreError("Google Play wants 2 to 8 phone screenshots")

    def change(edit):
        page = f"{edit}/listings/{path_part(language)}"
        if body:
            play("PATCH", page, {"language": language} | body)
        if screenshots:
            play("DELETE", f"{page}/phoneScreenshots")
            for file in screenshots:
                play("POST", f"{page}/phoneScreenshots", upload=file, kind="image/png" if file.lower().endswith("png") else "image/jpeg")
        return {"language": language, "texts": list(body), "screenshots": len(screenshots or [])}
    return play_edit(change)


@tool("Latest user reviews. Google Play only returns those of about the last week.", store=("string!", "ios or android"))
def reviews(store):
    if which(store) == "ios":
        data = apple("GET", f"/v1/apps/{app_id()}/customerReviews", sort="-createdDate", limit=50)["data"]
        return [{"id": r["id"], **{k: r["attributes"].get(k) for k in ("rating", "title", "body", "territory", "createdDate")}} for r in data]
    return [{"id": r["reviewId"], "comments": r.get("comments")} for r in play("GET", "/reviews", maxResults=50).get("reviews", [])]


@tool("Publishes an answer to a user review.", publishes=True, store=("string!", "ios or android"),
      review=("string!", "Review id"), text=("string!", "Answer; Google Play allows 350 characters"))
def review_reply(store, review, text):
    if which(store) == "ios":
        apple("POST", "/v1/customerReviewResponses", {"type": "customerReviewResponses", "attributes": {"responseBody": text},
                                                       "relationships": {"review": ref("customerReviews", review)}})
    else:
        if len(text) > 350:
            raise StoreError("Google Play allows 350 characters")
        play("POST", f"/reviews/{path_part(review)}:reply", {"replyText": text})
    return {"answered": review}


def which(store):
    if store not in ("ios", "android"):
        raise StoreError("store must be ios or android")
    return store


def path_part(value):
    return urllib.parse.quote(value, safe="")


# ---------- key entry, shell and MCP ----------

def ask_keys():
    def step(title, *questions, save):
        print(f"\n{title} (leave empty to skip)")
        given = []
        for question, kind in questions:
            value = (getpass.getpass if kind == "secret" else input)(f"  {question}: ").strip().strip("'\"")
            if not value:
                return print("  skipped")
            given.append((value, kind))
        try:
            save(*[Path(v).expanduser().read_text() if kind == "file" else v for v, kind in given])
            print("  saved")
        except StoreError as error:
            print(f"  not saved: {error}")
        except OSError as error:  # the text of a key must never be printed
            print(f"  not saved: {type(error).__name__}")

    step("App", ("iOS bundle id", "text"), ("Android package name", "text"), save=save_app)
    step("App Store Connect", ("Path of AuthKey_....p8", "file"), ("Key ID", "text"), ("Issuer ID", "text"), save=save_apple)
    step("Google Play", ("Path of the service account .json", "file"), save=save_google)
    step("Codemagic", ("API token (stays invisible)", "secret"), save=save_codemagic)
    step("GitHub", ("Personal access token (stays invisible)", "secret"), save=save_github)
    print("\nDone. You can delete the downloaded key files now.")


def answer(message):
    method, params = message.get("method"), message.get("params") or {}
    if method == "initialize":
        known = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
        wanted = params.get("protocolVersion")
        return {"protocolVersion": wanted if wanted in known else known[-1], "capabilities": {"tools": {}},
                "serverInfo": {"name": NAME, "version": "1.0.0"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [{"name": n, "description": t["description"] + (" Needs the owner's approval." if t["publishes"] else ""),
                           "inputSchema": t["schema"]} for n, t in TOOLS.items()]}
    if method == "tools/call":
        try:
            text, failed = json.dumps(run(params.get("name"), params.get("arguments")), ensure_ascii=False), False
        except StoreError as error:
            text, failed = str(error), True
        except Exception as error:
            text, failed = f"Unexpected {type(error).__name__}", True
        return {"content": [{"type": "text", "text": text}], "isError": failed}
    raise LookupError(method)


def serve():
    for line in sys.stdin:
        if not line.strip():
            continue
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            message = json.loads(line)
            if not isinstance(message, dict):
                raise ValueError
            if "id" not in message:
                continue
            reply["id"] = message["id"]
            reply["result"] = answer(message)
        except ValueError:
            reply["error"] = {"code": -32700, "message": "Invalid JSON"}
        except LookupError:
            reply["error"] = {"code": -32601, "message": "Method not found"}
        print(json.dumps(reply, ensure_ascii=False), flush=True)


def main(name, usage):
    """For the modules that are an MCP server of their own: only the tools that carry their name."""
    global NAME
    NAME = name
    for other in [n for n in TOOLS if not n.startswith(name + "_")]:
        del TOOLS[other]
    if sys.argv[1:2] == ["call"] and len(sys.argv) > 2:
        try:
            print(json.dumps(run(sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}), ensure_ascii=False, indent=1))
        except StoreError as error:
            sys.exit(str(error))
    elif len(sys.argv) > 1:
        sys.exit(usage)
    else:
        serve()


if __name__ == "__main__":
    if sys.argv[1:] == ["keys"]:
        ask_keys()
    elif sys.argv[1:2] == ["call"]:
        try:
            print(json.dumps(run(sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}), ensure_ascii=False, indent=1))
        except StoreError as error:
            sys.exit(str(error))
    elif sys.argv[1:2] == ["git-credential"] and len(sys.argv) == 3:
        sys.stdout.write(git_credential(sys.argv[2], sys.stdin.read().splitlines()))
    elif len(sys.argv) > 1:
        sys.exit(__doc__)
    else:
        serve()
