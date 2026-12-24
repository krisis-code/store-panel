#!/usr/bin/env python3
"""The owner's own hosting account through the REST API of its Plesk panel.

As an MCP server (stdio):  plesk.py
From a shell:              plesk.py call TOOL '{"json": "arguments"}'
The address, user name and password are entered in the panel.
"""
import json, re, sys, urllib.parse
import store
from store import StoreError, tool

METHODS = ("POST", "PUT", "PATCH", "DELETE")


def address(text):
    """Whatever was copied from the browser's address bar becomes https://host:port."""
    text = text.strip()
    try:
        parts = urllib.parse.urlsplit(text if "://" in text else "https://" + text)
        host, port = parts.hostname or "", parts.port or 8443
    except ValueError:
        host = ""
    if not host or parts.scheme != "https" or not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z][a-z0-9-]+", host):
        raise StoreError("The Plesk address looks like https://plesk.example.com:8443")
    return f"https://{host}:{port}"


def request(login, method, path, body=None):
    if not re.fullmatch(r"/[A-Za-z0-9_\-./%?&=@,:+]*", path) or ".." in path or "%2e" in path.lower() or path.startswith("//"):
        raise StoreError("path looks like /domains or /domains/12?name=value, without the address in front")
    return store.send(method, login["url"] + "/api/v2" + path, auth=(login["user"].encode(), login["password"].encode()),
                      headers={"Accept": "application/json"}, **({"json": body} if body is not None else {}))


def save_login(url, user, password):
    """Asks Plesk first. A refused password is not kept: trying it again and again could lock the account."""
    login = {"url": address(url), "user": user.strip(), "password": password}
    if not re.fullmatch(r"[^\s:]{1,100}", login["user"]) or not 1 <= len(password) <= 300:
        raise StoreError("User name or password is missing")
    try:
        request(login, "GET", "/domains")
    except StoreError as error:
        if "HTTP 401" not in str(error):
            store.save_key("plesk.json", json.dumps(login))
        raise
    store.save_key("plesk.json", json.dumps(login))


def ask(method, path, body=None):
    return request(json.loads(store.key("plesk.json")), method, path, body)


@tool("The sites of the hosting account with their ids, as Plesk lists them.")
def plesk_sites():
    return ask("GET", "/domains")


@tool("Reads anything else the account may see in Plesk's REST API. Changes nothing.", path=("string!", "Path after /api/v2, such as /domains/12"))
def plesk_read(path):
    return ask("GET", path)


@tool("Changes something in the hosting account through Plesk's REST API: a site, database, mailbox, FTP account and so on.", publishes=True,
      method=("string!", "POST, PUT, PATCH or DELETE"), path=("string!", "Path after /api/v2"), body=("object", "JSON body"))
def plesk_change(method, path, body=None):
    if method not in METHODS:
        raise StoreError("method must be POST, PUT, PATCH or DELETE")
    return ask(method, path, body)


if __name__ == "__main__":
    for other in [n for n in store.TOOLS if not n.startswith("plesk_")]:
        del store.TOOLS[other]
    store.NAME = "plesk"
    if sys.argv[1:2] == ["call"] and len(sys.argv) > 2:
        try:
            print(json.dumps(store.run(sys.argv[2], json.loads(sys.argv[3]) if len(sys.argv) > 3 else {}), ensure_ascii=False, indent=1))
        except StoreError as error:
            sys.exit(str(error))
    elif len(sys.argv) > 1:
        sys.exit(__doc__)
    else:
        store.serve()
