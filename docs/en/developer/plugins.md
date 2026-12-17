# Writing plugins

> **Note:** This is an entry point.
> [PLUGINS.md](https://github.com/erikwb/blueferry/blob/main/PLUGINS.md) is
> authoritative: the manifest, the bus contract, versioning and the security
> rules.

A plugin is its own program in its own Git repository. BlueFerry starts it
through D-Bus activation on the session bus and asks it for photos, card
items, "Send to" targets or popups. It imports only `blueferry.plugin_api`,
never BlueFerry's internals. The plugin API does not expose the iPhone
connection or messages. Plugins run with your user permissions and can
call other services on the session bus, including BlueFerry itself.

## What to read

| Topic | Where |
| --- | --- |
| The contract: manifest, settings, bus methods, API versions | [PLUGINS.md](https://github.com/erikwb/blueferry/blob/main/PLUGINS.md) |
| The library a plugin depends on | [`plugin-api/`](https://github.com/erikwb/blueferry/tree/main/plugin-api), released as `plugin-api-v<version>` tags |
| What users see of a plugin | [Plugins and companion tools](../user/plugins.md) |

## Community tools

These are maintained outside this repository.

- [blueferry-plugin-kit](https://github.com/joshii-h/blueferry-plugin-kit):
  helpers many plugins share (secrets in owner-only files or the desktop
  keyring, a safe clipboard, hardened HTTPS and WebDAV, the Nextcloud
  browser sign-in) and test doubles such as `FakeHost`, which plays
  BlueFerry's side of the contract without a bus.
- [blueferry-plugins-index](https://github.com/joshii-h/blueferry-plugins-index):
  the curated list behind `blueferry plugins available`. A pull request
  with your plugin's entry and a release tag gets it listed.

## Plugins to learn from

| Plugin | Shows |
| --- | --- |
| [immich](https://github.com/joshii-h/blueferry-plugin-immich) | The Photos capability: thumbnails and originals from a server |
| [calendar](https://github.com/joshii-h/blueferry-plugin-calendar) | A card with popups (`card`, `notify`) |
| [webdav](https://github.com/joshii-h/blueferry-plugin-webdav) | "Send to" targets (`share`) and the Nextcloud browser sign-in |
| [localsend](https://github.com/joshii-h/blueferry-plugin-localsend) | Card actions that send files, receiving from other devices |
| [shortcuts](https://github.com/joshii-h/blueferry-plugin-shortcuts) | A local HTTP endpoint for the iPhone, set up with a QR code |
| [airpods](https://github.com/joshii-h/blueferry-plugin-airpods) | A small card plugin that only listens to Bluetooth broadcasts |
| [watch](https://github.com/joshii-h/blueferry-plugin-watch) | A small card plugin that reads another service (oFono) read-only |

## Try your plugin

```bash
blueferry plugins install https://github.com/me/blueferry-plugin-x --ref v0.1.0
blueferry cards            # what card plugins return
blueferry plugins list
```

Plugins run with the user's permissions and are not sandboxed; see
"Security" in PLUGINS.md for what BlueFerry checks before it shows a
plugin's text or opens its links.
