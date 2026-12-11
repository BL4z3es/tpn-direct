# Test plan: Windows laptop client, Linux VPS server

Do the steps in sequence. Each step has a pass condition. When a step fails, stop and keep the
files that "Collect" names. Do not go to the next step.

Record the results in [`m0-findings.md`](m0-findings.md).

## 0. Before you start

- **Do not replace your tailnet policy with [`policy/tailnet.hujson`](../policy/tailnet.hujson).**
  That file has only the tpn rules. Under default-deny, it removes all other access in your
  tailnet, for example SSH from your laptop to the VPS and the easy-deploy CI path. Merge its
  `tagOwners`, `grants`, `autoApprovers` and `tests` into your current policy.
- Make two auth keys in the admin console: one with `tag:vpn-server`, and one with
  `tag:vpn-client` (reusable, pre-approved).
- Get the packages. Open the `build` run of your branch under GitHub Actions, then download the
  artifacts `client-windows-x86_64` (or `client-windows-arm64`) and `server-linux`.
- On the laptop, write down your egress IP before tpn: `Invoke-RestMethod https://api.ipify.org`.

## 1. VPS (server)

If the easy-deploy workflow deploys `main` to this VPS, `tpn-direct.service` is already there.
Otherwise use the `server-linux` tarball: `sudo ./install.sh`.

```bash
sudo tailscale up --auth-key=tskey-auth-SERVER --advertise-tags=tag:vpn-server --advertise-exit-node
```

```bash
sysctl net.ipv4.ip_forward net.ipv6.conf.all.forwarding
```

```bash
systemctl status tpn-direct tpn-server --no-pager
```

From a different tailnet device (not the VPS itself):

```bash
curl -s http://<VPS tailnet IP>:8443/v1/health
```

**Pass:** both sysctls are `1`. One service is `active (running)`. `/v1/health` returns JSON.
In the admin console, the VPS shows "Exit node" with no "needs approval" mark.
**Collect:** `journalctl -u tpn-direct -u tpn-server -n 200`.

## 2. Laptop: install

Tailscale for Windows must be installed and its service running.

**Important:** tpn drives the official Tailscale service. It does not run a second one. If the
laptop is logged in to Tailscale as your user, tpn keeps that login and tries to add
`tag:vpn-client` to it. For a clean test, log out first so that tpn logs in with the client key:

```powershell
tailscale logout
```

Run `tpn-<v>-windows-<arch>-setup.exe`.

**Pass:** the installer completes. `Get-Service tpn` shows `Running`. The tray icon is grey.
**Collect:** the installer log (`%TEMP%\Setup Log *.txt`), the Application event log (source `tpn`).

## 3. Laptop: connect with no block (direct)

Tray icon > Settings: paste the `tag:vpn-client` key. Then press Connect.

```powershell
& "C:\Program Files\tpn\tpn.exe" status
Invoke-RestMethod https://api.ipify.org
Get-Process tor -ErrorAction SilentlyContinue
(Get-ItemProperty HKLM:\SYSTEM\CurrentControlSet\Services\Tailscale).Environment
```

**Pass:** phase `connected`, transport `direct`. The egress IP is the VPS public IP. No `tor`
process. The registry `Environment` has no `HTTPS_PROXY`.
**Collect:** `C:\ProgramData\tpn\tpnd.log`, `C:\ProgramData\tpn\state.json`,
`tailscale status --json`.

Press Disconnect. **Pass:** the egress IP is your original IP again.

## 4. Laptop: connect with Tailscale blocked (tor)

This is the test that matters. It shows that the main idea of the product works. Run in an
elevated PowerShell:

```powershell
$hosts = @("controlplane.tailscale.com", "login.tailscale.com", "log.tailscale.io") + (1..28 | ForEach-Object { "derp$_.tailscale.com" })
$ips = $hosts | ForEach-Object { try { [System.Net.Dns]::GetHostAddresses($_) } catch {} } | ForEach-Object { $_.IPAddressToString } | Sort-Object -Unique
New-NetFirewallRule -DisplayName "tpn-test-block" -Direction Outbound -Action Block -RemoteAddress $ips
```

Connect from the tray. Tor bootstrap can take up to 3 minutes.

**Pass:** phase `connected`, transport `tor`. The egress IP is the VPS public IP. A `tor` process
runs. The registry `Environment` has `HTTPS_PROXY=http://127.0.0.1:9080`.
**Record:** the time to connect, and the `Health` strings in `tailscale status --json`.
`CONTROL_HEALTH_MARKERS` in `src/tpn/tailscale.py` uses these strings, and nobody has checked
them yet.

Remove the block. Keep the VPN connected:

```powershell
Remove-NetFirewallRule -DisplayName "tpn-test-block"
```

**Record:** does tpn stay on tor (correct: it probes only at connect time), and do traffic and
the tray icon stay correct for 10 minutes?

## 5. Laptop: crash recovery

Connect over tor again (step 4, with the block). Then kill the service as a crash would:

```powershell
Stop-Process -Name tpn -Force
Start-Sleep 5
Get-Process tor -ErrorAction SilentlyContinue
```

**Pass:** no `tor` process remains. Windows restarts the `tpn` service in less than a minute.
After the restart, the registry `Environment` has no `HTTPS_PROXY`, `state.json` says
`recovered after an unclean stop`, and `tailscale status` works. Remove the firewall rule.

## 6. Laptop: reboot and auto-connect

```powershell
& "C:\Program Files\tpn\tpn.exe" prefs set auto_connect=true
```

Reboot. Do not sign in for 2 minutes. Then sign in.

**Pass:** the tray icon shows connected without a click. The egress IP is the VPS public IP.

## 7. Laptop: uninstall

Uninstall from Settings > Apps.

**Pass:** the `tpn` service is gone, no `tor` process, no `HTTPS_PROXY` in the Tailscale
registry value, and Tailscale still works without the exit node.

## Linux client (optional, on a second Linux machine, not the VPS)

A client and a server must not be the same node. Run [`scripts/e2e.sh`](../scripts/e2e.sh)
on a Linux VM, first without a block and then with `BLOCK=1`.
