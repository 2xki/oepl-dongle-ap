# Making the note board public

The station runs on a Pi at home. To put it on the internet without opening ports on your home
router, the Pi connects **out** to a server you control, and a reverse proxy there serves it over
HTTPS. Two ways to build that link:

- **A. WireGuard** (recommended if your server already runs it): the Pi becomes a WireGuard peer,
  and the proxy talks to the Pi's WireGuard address.
- **B. Reverse SSH tunnel** (`autossh`): nothing new to install on the server besides a locked-down
  user.

```
A: visitor ──https──► server: Caddy/nginx :443 ──► 10.8.0.20:8080 ══WireGuard══► Pi (wg0 10.8.0.20)
B: visitor ──https──► server: Caddy/nginx :443 ──► 127.0.0.1:8080 ══ssh -R═════► Pi 127.0.0.1:8080
```

The addresses below are examples: server `10.8.0.1`, Pi `10.8.0.20` in a `10.8.0.0/24`
WireGuard network. Use a free address from your own network.

---

## A. WireGuard

### A1. On the Pi: keys and interface

```sh
sudo apt install -y wireguard
wg genkey | sudo tee /etc/wireguard/pi.key | wg pubkey | sudo tee /etc/wireguard/pi.pub
sudo chmod 600 /etc/wireguard/pi.key
```

Create `/etc/wireguard/wg0.conf` from [deploy/wireguard-pi.conf](../deploy/wireguard-pi.conf)
(Pi address, Pi private key, server public key and endpoint). `AllowedIPs` lists only the
server's WireGuard address, so the Pi doesn't route anything else through the tunnel.
`PersistentKeepalive` keeps the connection open from behind the home router.

### A2. On the server: add the Pi as a peer

Add this to the server's WireGuard config, so it survives restarts:

```ini
[Peer]
# oepl note board Pi
PublicKey = <contents of the Pi's /etc/wireguard/pi.pub>
AllowedIPs = 10.8.0.20/32
```

Then load it **without restarting the interface** (your other peers stay connected):

```sh
sudo wg set wg0 peer <PI_PUBLIC_KEY> allowed-ips 10.8.0.20/32
```

### A3. On the Pi: bring it up and check

```sh
sudo systemctl enable --now wg-quick@wg0
ping -c 3 10.8.0.1            # the server's WireGuard address
sudo wg show                  # "latest handshake" should be recent
```

### A4. Point the station at the WireGuard address

In `config.toml`:

```toml
[web]
host = "10.8.0.20"                  # the Pi's WireGuard address: only reachable through the tunnel
trusted_proxies = ["10.8.0.1"]      # the server's WireGuard address (where Caddy connects from)
```

The station then binds to the WireGuard interface only, so the Pi's LAN and the internet can't
reach it directly. It has to start after `wg0` is up. Uncomment the WireGuard lines in
[deploy/oepl-station.service](../deploy/oepl-station.service) (or add a drop-in with
`sudo systemctl edit oepl-station`):

```ini
[Unit]
After=wg-quick@wg0.service
Wants=wg-quick@wg0.service
```

Restart: `sudo systemctl daemon-reload && sudo systemctl restart oepl-station`. On the server,
`curl -I http://10.8.0.20:8080/` should answer `200`.

### A5. On the server: Caddy

Create a DNS record (`A`/`AAAA`) for e.g. `notes.example.com` pointing at the server. Then add
a site block to your Caddyfile. See [deploy/Caddyfile](../deploy/Caddyfile):

```caddy
notes.example.com {
	request_body {
		max_size 10MB
	}
	reverse_proxy 10.8.0.20:8080 {
		header_up X-Forwarded-For {remote_host}
	}
}
```

Validate and reload without disturbing your other sites:

```sh
caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy
```

nginx users: [deploy/nginx.conf](../deploy/nginx.conf) works the same way. Replace
`127.0.0.1:8080` with `10.8.0.20:8080`.

---

## B. Reverse SSH tunnel

### B1. On the server: a locked-down tunnel user

```sh
sudo useradd --create-home --shell /usr/sbin/nologin tunnel
sudo mkdir -p /home/tunnel/.ssh
```

On the **Pi**, make a key for the `oepl` user:

```sh
sudo -u oepl ssh-keygen -t ed25519 -N "" -f /home/oepl/.ssh/oepl_tunnel
sudo cat /home/oepl/.ssh/oepl_tunnel.pub
```

Put that key in the server's `/home/tunnel/.ssh/authorized_keys`, restricted to this one forward:

```
restrict,port-forwarding,permitlisten="127.0.0.1:8080",command="/bin/false" ssh-ed25519 AAAA... oepl@pi
```

### B2. On the Pi: the tunnel service

```sh
sudo apt install -y autossh
sudo -u oepl ssh -i /home/oepl/.ssh/oepl_tunnel tunnel@your-server.example.com   # accept the host key once, it then exits
sudo cp deploy/oepl-tunnel.service /etc/systemd/system/
sudo nano /etc/systemd/system/oepl-tunnel.service          # set the server name
sudo systemctl daemon-reload && sudo systemctl enable --now oepl-tunnel
```

Keep `host = "127.0.0.1"` and `trusted_proxies = ["127.0.0.1", "::1"]` in `config.toml`: the
tunnel ends on the Pi's localhost.

### B3. On the server: HTTPS reverse proxy

Use [deploy/Caddyfile](../deploy/Caddyfile) or [deploy/nginx.conf](../deploy/nginx.conf) with
`127.0.0.1:8080` as the upstream.

---

## Why `trusted_proxies` matters

The proxy sets `X-Forwarded-For` to the visitor's address. The station uses that for its
per-visitor rate limits, but only believes the header when the request comes from an address in
`trusted_proxies`. Otherwise anyone could fake it to get around the limits.

## Security checklist

- [ ] `[admin] password_hash` is set (otherwise `/admin` is disabled) and the password is long.
- [ ] The site is only reachable over HTTPS: Basic auth sends the password with every request.
- [ ] The station binds to `127.0.0.1` or the WireGuard address, never `0.0.0.0`.
- [ ] `config.toml` and `data/` are readable only by the `oepl` user.
- [ ] Limits in `[limits]` suit you. `min_update_interval_s` also protects the tag's battery.
- [ ] WireGuard: the Pi's `AllowedIPs` contains only the server's address. SSH: the tunnel key is
      restricted with `restrict,port-forwarding,permitlisten=...`.

Notes go on the display **without moderation**. Keep an eye on `/admin`, and delete anything you
don't want shown: the previous note comes back.
