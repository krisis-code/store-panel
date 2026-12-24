#!/usr/bin/env python3
"""The owner's own domains at Cloudflare through its official API.

As an MCP server (stdio):  cloudflare.py
From a shell:              cloudflare.py call TOOL '{"json": "arguments"}'
The API token is entered in the panel.
"""
import re
import store
from store import StoreError, tool

API = "https://api.cloudflare.com/client/v4"
RECORD = ("id", "type", "name", "content", "proxied", "ttl", "priority", "comment")


def request(token, method, path, body=None):
    return store.send(method, API + store.api_path(path), headers={"Authorization": "Bearer " + token}, **({"json": body} if body is not None else {}))


def save_token(text):
    """Asks Cloudflare first and keeps only a token that works."""
    text = text.strip()
    if text.startswith("cfk_") or re.fullmatch(r"[0-9a-f]{37}", text):
        raise StoreError("This is the Global API Key, which can do everything in the account. An API token is needed")
    if not re.fullmatch(r"[A-Za-z0-9_-]{40,200}", text):
        raise StoreError("This is not a Cloudflare API token")
    if not request(text, "GET", "/zones?per_page=5").get("result"):
        raise StoreError("GET /zones: the token works but sees no domain; it needs Zone Read for the domains")
    store.save_key("cloudflare.token", text)


def ask(method, path, body=None):
    return request(store.key("cloudflare.token"), method, path, body)


def pages(path, most=40):
    rows, page = [], 1
    while page <= most:
        data = ask("GET", f"{path}?per_page=50&page={page}")
        rows += data.get("result") or []
        if page >= (data.get("result_info") or {}).get("total_pages", 1):
            break
        page += 1
    return rows


@tool("The domains the token can see: id, state, name servers and plan.")
def cloudflare_domains():
    return [{"id": z["id"], "name": z["name"], "status": z.get("status"), "paused": z.get("paused"), "name_servers": z.get("name_servers"),
             "plan": (z.get("plan") or {}).get("name")} for z in pages("/zones")]


@tool("All DNS records of one domain.", domain=("string!", "Such as example.com"))
def cloudflare_dns(domain):
    zone = next((z["id"] for z in pages("/zones") if z["name"] == domain.strip().lower()), None)
    if not zone:
        raise StoreError(f"{domain} is not among the domains of this token")
    return {"zone_id": zone, "records": [{k: r[k] for k in RECORD if r.get(k) is not None} for r in pages(f"/zones/{zone}/dns_records")]}


@tool("Reads anything else the token may see in Cloudflare's API. Changes nothing.", path=("string!", "Path after /client/v4, such as /zones/ID/settings"))
def cloudflare_read(path):
    return ask("GET", path)


@tool("Changes something at Cloudflare: a DNS record, a setting, or clears the cache. A wrong DNS record can take a site down; read the old value first.",
      publishes=True, method=("string!", "POST, PUT, PATCH or DELETE"), path=("string!", "Path after /client/v4"), body=("object", "JSON body"))
def cloudflare_change(method, path, body=None):
    if method not in store.CHANGES:
        raise StoreError("method must be POST, PUT, PATCH or DELETE")
    return ask(method, path, body)


if __name__ == "__main__":
    store.main("cloudflare", __doc__)
