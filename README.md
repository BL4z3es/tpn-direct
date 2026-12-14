# tpn-direct

Gets a device onto a Tailscale tailnet **through Tor**, routes all its traffic out through a
tailnet node tagged `tag:vpn-server`, and drops Tor once the direct path is proven to work.

The point: a network that blocks Tailscale can't stop the device joining, and the local
network/ISP sees only encrypted WireGuard (or Tor) traffic, never the destinations.

## What it is (and isn't)

- **The tunnel is Tailscale's exit-node feature.** tpn does not move packets. It adds:
  1. Tor bootstrap, so tailscaled can log in and reach DERP when Tailscale is blocked.
  2. Server discovery and health checks over a small FastAPI control API.
  3. A safe switch from Tor to direct, with rollback and a watchdog.
- **Who may connect is set by the tailnet policy** ([`policy/tailnet.hujson`](policy/tailnet.hujson)),
  not by tpn code. Only `tag:vpn-server` nodes are auto-approved as exit nodes and expose
  the API. Clients receive no inbound grants.
- **Clients: Linux, Windows (x64 and ARM64), Android. Server: Linux only.**

| Platform | Package | How it steers tailscaled |
|---|---|---|
| Linux x86_64 / arm64 | `tpn-<v>-linux-*.tar.gz` (one binary; distro tor) | a private tailscaled, or a systemd drop-in |
| Windows x64 / ARM64 | `tpn-<v>-windows-*-setup.exe` installer, or `tpn-<v>-windows-*.zip` (tor bundled) | `HTTPS_PROXY` in the Tailscale service's registry environment |
| Android | `tpn-direct-<v>-android.apk` | built into the app: a tailscale-android build with tor inside ([android/](android/README.md)) |
| VPN server (Linux) | `tpn-server-<v>-linux.tar.gz` | n/a: `tpn serve` beside the host's tailscaled |

Every package is built by [`.github/workflows/build.yml`](.github/workflows/build.yml); a `v*`
tag publishes them as a release. The bundled tor (Windows, Android) is the Tor Project's
expert bundle, rejected unless its signature chains to the pinned Tor Browser key
([`packaging/fetch-tor.sh`](packaging/fetch-tor.sh)). iOS is not supported.

## Daemon and app

On a client, the agent runs as a **daemon** that owns tor and tailscaled: the `tpn` Windows
service (LocalSystem, started at boot), or `tpn daemon` under systemd on Linux
([`packaging/linux/tpn.service`](packaging/linux/tpn.service)). Everything else drives it over a
local control API on `127.0.0.1:9081`, authenticated by a token file only the machine's users can
read ([`docs/control-api.md`](docs/control-api.md)):

- **`tpn-app`**, the Windows tray app: coloured status icon, connect/disconnect, server choice,
  Tor options, auth key, logs. It runs unelevated; closing it never drops the VPN.
- **`tpn up` / `tpn down` / `tpn status` / `tpn servers` / `tpn prefs` / `tpn set-key`** from a
  terminal.

The daemon retries failed connections with backoff, keeps the user's choices in
`prefs.json`, can connect automatically at boot (`auto_connect`), and disconnects cleanly when the
service stops. The old foreground `tpn connect` still works; the two refuse to run at once.

## How a client connects

```
tor_starting → tor_ready → tailnet_up → probing → going_direct → connected
```

1. Start a private `tor` with an HTTP CONNECT proxy on `127.0.0.1:9080`.
2. Start tailscaled with `HTTPS_PROXY` pointing at it. Control and DERP traffic go
   through Tor; direct WireGuard UDP does not.
3. `tailscale up` with a tagged auth key.
4. **Probe** `controlplane.tailscale.com` and a DERP server *without* the proxy. This runs
   before an exit node is set, because afterwards every probe would succeed by going through
   the VPN.
5. If reachable: restart tailscaled without the proxy and confirm it reconnects to the
   coordination server, then stop Tor. If it doesn't reconnect, roll back to Tor. If the
   probe fails, keep Tor for control traffic only.
6. Pick the fastest healthy `tag:vpn-server` peer (`GET /v1/health`) and set it as the
   exit node.
7. Watchdog loop: restarts Tor if it dies, falls back to Tor if the coordination server stays
   unreachable on the direct path, and re-picks a server if the exit node goes offline.

## Quick start

### 1. Tailnet policy
Paste [`policy/tailnet.hujson`](policy/tailnet.hujson) into the admin console (Access controls),
then create two auth keys: one tagged `tag:vpn-server` and one tagged `tag:vpn-client`.

### 2. VPN server (Linux)

**Packaged:** unpack `tpn-server-<v>-linux.tar.gz` on a node that is already `tailscale up`
with a `tag:vpn-server` key and `--advertise-exit-node`, then `sudo ./install.sh`. It enables IP
forwarding, installs into `/opt/tpn-server` and starts `tpn-server.service`.

**From git, deployed by easy-deploy** (this repository's own server):
The node needs `tag:vpn-server` (alongside any other tag it has) and must advertise itself as
an exit node:
```sh
sudo sysctl -w net.ipv4.ip_forward=1 net.ipv6.conf.all.forwarding=1
sudo tailscale set --advertise-exit-node
sudo deploy/install.sh --ci-key     # builds /srv/tpn-direct, starts tpn-direct.service
```
`tpn serve` binds the node's tailnet IP on port 8443 and answers tailnet peers only. After
that, every push to `main` deploys through [easy-deploy](https://github.com/BL4z3es/easy-deploy)
and rolls back if `/v1/health` stops answering. Settings: [`deploy/easy-deploy.conf`](deploy/easy-deploy.conf).
No Caddy: the API is tailnet-only and checks the caller's address itself.

### 3. Client

**Android:** install the APK, log in with **Use an auth key** (a `tag:vpn-client` key), switch
the VPN on. Details and caveats: [android/README.md](android/README.md).

**Windows** (official Tailscale client installed): run `tpn-<v>-windows-<arch>-setup.exe`. It
installs and starts the `tpn` service and puts `tpn` in the tray. Open it, paste a `tag:vpn-client`
auth key under Settings once, and press Connect. From the zip instead: elevated
`.\tpn.exe service-install`, then `.\tpn.exe set-key` and `.\tpn.exe up`. See the zip's README.txt.

**Linux** (root, `tor` and `tailscaled` installed), from the tarball or `pip install .`:
```sh
sudo install -m644 tpn.service /etc/systemd/system/ && sudo systemctl enable --now tpn
sudo tpn set-key                             # paste a tag:vpn-client key once
sudo tpn up                                  # waits until connected
sudo tpn status
sudo tpn down
```
Or without the daemon, in the foreground: `TPN_AUTH_KEY=tskey-auth-... tpn connect` (Ctrl-C
disconnects; `tpn status` / `tpn disconnect` from another shell).
Flags (`up` and `connect`): `--no-tor` (skip Tor), `--keep-tor` (never drop it), `--server NAME`.
Persistent choices: `tpn prefs set keep_tor=true server=vpn-fra-1 auto_connect=true`.
If Tor itself is blocked, set obfs4 bridges:
`TPN_TOR_BRIDGES='["obfs4 1.2.3.4:443 FINGERPRINT cert=... iat-mode=0"]'`.

By default tpn runs its **own** tailscaled (`TPN_DAEMON_MODE=managed`, TUN `tpn0`, state in
`/var/lib/tpn`). To steer the distro's `tailscaled.service` instead, use
`TPN_DAEMON_MODE=systemd`. All settings are listed in [`src/tpn/config.py`](src/tpn/config.py).

## Development
```sh
uv sync
uv run ruff check . && uv run pytest
android/test.sh                               # the Android app's Go controller
python packaging/build_client.py --platform linux-x86_64   # needs: uv sync --group build
packaging/build_server.sh
```
Everything that touches the outside world (tor, the tailscale CLI, HTTP) is injected, so the
state machine is tested with fakes. Real end-to-end testing needs two machines: see
[`docs/test-plan.md`](docs/test-plan.md) (Windows laptop and Linux VPS, step by step),
[`docs/m0-runbook.md`](docs/m0-runbook.md) and [`scripts/e2e.sh`](scripts/e2e.sh).

## Known gaps (read before trusting this)
- **Windows (service, app, installer) and Android are new and have not been run against a real
  tailnet yet.** CI builds
  and smoke-tests every package and unit-tests the logic, but nobody has connected with them.
- **Unverified against a real block.** The M0 runbook has not been run yet. Whether
  tailscaled logs in cleanly over Tor, and which health strings mean "lost control", are
  assumptions until it is.
- **No kill switch.** If tailscaled dies or the exit node is cleared, traffic goes out
  unencrypted over the normal route. After a crash, tpn clears the stale tor proxy and the exit
  node when it starts again: the device goes back to its normal route, not to a blocked one. If hiding traffic from the ISP is a hard requirement, that's the next thing
  to build.
- **Tailscale Inc. knows your identity.** This hides traffic from the local network, not from
  the coordination server.
