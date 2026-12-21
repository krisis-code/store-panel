# Store Panel

Let an AI assistant handle your App Store and Google Play releases, with your keys on your own server.

[Türkçe](README.tr.md)

<p>
  <img src="docs/status.png" width="32%" alt="Status page: version 2.4.0 is in Apple's review, and 20 percent of Google Play users have it">
  <img src="docs/keys.png" width="32%" alt="Keys page: numbered steps with a button to each store page">
  <img src="docs/settings.png" width="32%" alt="Settings page: forms for the app ids and the keys">
</p>

It has two parts that share one key folder:

- **The panel** is a small website with a password. You see where your app stands in both stores, read reviews, and enter the keys. Every key has step-by-step instructions with direct links. The panel cannot publish anything. Its texts are in Turkish.
- **The MCP server** gives an assistant such as Claude Code the tools to prepare and send releases. It talks only to the official APIs of Apple, Google and Codemagic.

> **Status:** the tests run against pretend stores. Try the reading tools with your own keys before you trust it with a release.

## Start the panel

You need Docker and a proxy that adds HTTPS, such as Caddy, Traefik or nginx.

```sh
git clone https://github.com/krisis-code/store-panel.git
cd store-panel
mkdir keys && sudo chown 10001:10001 keys && sudo chmod 700 keys
docker compose up -d --build
docker compose exec panel python panel.py user YOUR_NAME
```

The last command prints a first password. The panel asks you for a new one when you sign in. Run the command again if you forget your password.

Point your proxy at `127.0.0.1:8000`, sign in, and open **Anahtarlar** (Keys).

To try it on your own computer without HTTPS, add `INSECURE_HTTP: "1"` to the environment in `compose.yml`.

## Connect an assistant

The MCP server runs where the key folder is and needs the packages in `requirements.txt`. The user that runs it must be able to read the folder.

```json
{
  "mcpServers": {
    "store-panel": {
      "command": "python3",
      "args": ["/path/to/store-panel/store.py"],
      "env": { "STORE_KEYS": "/path/to/store-panel/keys" }
    }
  }
}
```

You can call the same tools from a shell:

```sh
STORE_KEYS=keys python3 store.py call status
STORE_KEYS=keys python3 store.py call reviews '{"store": "ios"}'
```

## Tools

| Tool | What it does | Needs `confirm` |
| --- | --- | --- |
| `status` | Versions, builds and review state in both stores | |
| `reviews` | Latest user reviews | |
| `review_reply` | Publishes an answer to a review | yes |
| `ios_prepare` | Creates or updates a version: what's-new text, attached build | |
| `ios_screenshot_rules` | Apple's current picture sizes and device groups | |
| `ios_screenshots` | Uploads screenshots to a version that is open for changes | |
| `ios_submit` | Sends a version to Apple's review | yes |
| `ios_release` | Publishes an approved version that waits for you | yes |
| `android_release` | Puts an `.aab` or an uploaded version code on a track, also in stages | yes |
| `android_listing` | Changes store texts and phone screenshots | yes |
| `build_apps`, `build_status`, `build_download` | Reads Codemagic builds and downloads their files | |
| `build_start` | Starts a Codemagic build | yes |

Tools with a visible result refuse to run unless the call contains `confirm: true`. This reminds the assistant to ask you first. It is not a lock: an assistant that ignores your instructions can set it. Keep your client's own approval prompt on for these tools.

## Security

- Keys are stored as files that only their owner can read. They are **not encrypted**, so anyone with root access to the server can read them.
- The panel never shows a stored key again. It shows only the Apple Key ID and the Google account's email address.
- Passwords are stored as scrypt hashes. Six wrong attempts block an address for 15 minutes.
- A new password ends all other sessions. Otherwise, a session lasts for 30 days after your last visit.
- Give the keys only the rights they need: **App Manager** at Apple, and only your app at Google Play.

To report a security problem, use **Report a vulnerability** on the repository's Security tab, not a public issue.

## Settings

| Variable | Meaning | Default |
| --- | --- | --- |
| `STORE_KEYS` | Key folder | `~/.store-panel` (`/keys` in Docker) |
| `PHONE_URL` | Address of a test phone page on the same site; adds a "Telefon" tab to the menu | none |
| `BASE_PATH` | Path below which the panel is served, such as `/store` | none |
| `PROXIES` | Number of proxies in front that set `X-Forwarded-For`; `0` for none | `1` |
| `INSECURE_HTTP` | `1` allows sign-in without HTTPS, for local tests only | off |

## Tests

```sh
pip install -r requirements.txt
python -m unittest test_store test_panel
```

## License

[MIT](LICENSE). The Familjen Grotesk font in `static` has its own [license](static/font-LICENSE.txt) (SIL OFL 1.1).

This project is not affiliated with Apple, Google or Codemagic.
