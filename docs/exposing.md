# Making the note board public

The station on the Pi listens only on `127.0.0.1:8080`. To put it on the internet without opening
ports on your home router, the Pi opens an **outbound reverse SSH tunnel** to a server you control.
A reverse proxy on that server then serves it over HTTPS.

```
visitor ──https──► server: nginx/Caddy :443 ──► server 127.0.0.1:8080 ══ssh -R══► Pi 127.0.0.1:8080
```

Alternatives that work the same way: WireGuard between Pi and server (proxy to the Pi's WG
address), or Cloudflare Tunnel.

## 1. On the server: a locked-down tunnel user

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

## 2. On the Pi: the tunnel service

```sh
sudo apt install -y autossh
sudo -u oepl ssh -i /home/oepl/.ssh/oepl_tunnel tunnel@your-server.example.com   # accept the host key once, it then exits
sudo cp deploy/oepl-tunnel.service /etc/systemd/system/
sudo nano /etc/systemd/system/oepl-tunnel.service          # set the server name
sudo systemctl daemon-reload && sudo systemctl enable --now oepl-tunnel
```

On the server, `curl -I http://127.0.0.1:8080/` should now answer.

## 3. On the server: HTTPS reverse proxy

- **Caddy:** add [deploy/Caddyfile](../deploy/Caddyfile) to your Caddyfile. Certificates are automatic.
- **nginx:** use [deploy/nginx.conf](../deploy/nginx.conf). Get a certificate with certbot. It also
  rate-limits `POST /note` at the proxy.

Both set `X-Forwarded-For` to the visitor's address. Because the tunnel ends on the Pi's
localhost, keep `trusted_proxies = ["127.0.0.1", "::1"]` in `config.toml`. The app only believes
`X-Forwarded-For` from those addresses, and uses it for its per-visitor rate limits.

## Security checklist

- [ ] `[admin] password_hash` is set (otherwise `/admin` is disabled) and the password is long.
- [ ] The site is only reachable over HTTPS: Basic auth sends the password with every request.
- [ ] `config.toml` and `data/` are readable only by the `oepl` user.
- [ ] Limits in `[limits]` suit you. `min_update_interval_s` also protects the tag's battery.
- [ ] The tunnel key is restricted with `restrict,port-forwarding,permitlisten=...` as above.

Notes go on the display **without moderation**. Keep an eye on `/admin`, and delete anything you
don't want shown: the previous note comes back.
