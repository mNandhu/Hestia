# Deploying Hestia

Hestia is meant to run on one always-on machine on your tailnet. Clients use
`http://hestia:8080/services/<id>/...` and the dashboard is at `http://hestia/`
(port 8081 on bare metal, unless you set `HESTIA_ADMIN_PORT`).

There are two ways to run it:

- [Docker Compose with a Tailscale sidecar](#docker-compose) (this directory), or
- [bare metal](#bare-metal) next to the host's own `tailscaled`.

Read [Security notes](#security-notes) whichever you choose. Whoever holds the API key
can run commands on every host Hestia can reach.

## Docker Compose

`compose.yaml` runs two containers:

- `tailscale` joins the tailnet as the node `hestia`.
- `hestia` runs in the same network namespace. Both listeners are reachable on the
  tailnet only, since nothing is published on the Docker host.

The tailscale container uses kernel networking (`/dev/net/tun`, `NET_ADMIN`). In
userspace mode Hestia would have no route to other tailnet machines.

### Setup

Run these from `deploy/`:

```bash
cp .env.example .env               # TS_AUTHKEY (first start only); HESTIA_TARGET / HESTIA_UID if needed
cp hestia.env.example hestia.env   # HESTIA_API_KEY (openssl rand -hex 32) and command secrets
mkdir -p config ssh tailscale/state
cp ../hestia.example.yml config/hestia.yml   # then edit
docker compose up -d --build
docker compose logs -f hestia
```

Runtime state stays in `config/`, `ssh/` and `tailscale/`, which are gitignored.

- **`config/` holds `hestia.yml`** and, once a node or an argument is chosen for a service, `hestia.state.json`. It is mounted as a directory and must be writable by
  the image user. Dashboard saves write a temporary file next to `hestia.yml`, rename it
  over the original and fsync the directory. Relative paths in commands (Ansible
  playbooks, for example) resolve against this directory, so keep them in it.
- **`ssh/` is mounted read-only as `~/.ssh`.** Put three things in it:
  - a key used only for Hestia (`id_ed25519`, mode 0600);
  - `known_hosts` for every host the commands reach. Fill it with
    `ssh-keyscan <host> >> ssh/known_hosts` and compare the fingerprints;
  - optionally `config`, with `Host` aliases, `User` and so on.

  The image sets `BatchMode yes`, `StrictHostKeyChecking yes` and `UpdateHostKeys no`
  in `/etc/ssh/ssh_config.d/`. An unknown host key fails the command instead of
  prompting or being learned. `ssh/config` is read first, so it can override these
  settings; don't.
- **The image user is UID/GID 1000** (`hestia`). If your `config/` and `ssh/` belong to
  another user, set `HESTIA_UID` and `HESTIA_GID` in `.env` and rebuild. A 0600 key is
  readable only by its owner, and `ssh` refuses to run under a UID it can't find in
  `/etc/passwd`, so `user:` overrides in compose don't work either.
- **Ansible.** Set `HESTIA_TARGET=ansible` to build the image with `ansible-core`
  (`ansible-playbook`). It has its own environment under `/opt/ansible`.
- **DNS.** `TS_ACCEPT_DNS=true` lets `hestia.yml` and `ssh` targets use MagicDNS names.
  To check that a name resolves, run
  `docker compose exec hestia python -c 'import socket; print(socket.gethostbyname("<host>"))'`.
  If MagicDNS is off in your tailnet, use tailnet IPs or full `*.ts.net` names.
- **Dashboard port.** `hestia.env.example` sets `HESTIA_ADMIN_PORT=80`, so the dashboard
  opens at `http://hestia/`. The image user can bind it because Docker lets any user bind
  low ports inside a container's network namespace. The proxy keeps its own port (8080),
  so proxied apps never share an origin with the dashboard.
- **Listeners.** Leave `HESTIA_HOST` at its default here. Inside the sidecar's network
  namespace `0.0.0.0` means the tailnet, loopback and this project's Docker network,
  which has no other members. The image health check and `tailscale serve` connect
  over `127.0.0.1`, so binding only the tailnet address would break both.
- **Startup.** `hestia` waits until the tailscale container reports a tailnet address.
  A start or status command that runs before routes settle reports `unknown`, and the
  next check corrects it.
- **Health and shutdown.**
  - The image health check calls `/health` on the proxy port every 30 seconds. Each
    check adds an access-log line.
  - `docker compose stop` sends SIGTERM. Hestia stops taking requests and drains
    in-flight ones within `stop_grace_period` (30 s). After that Docker kills it.
- **Building without Compose.**
  - `docker build -t hestia .` builds the plain image and
    `docker build --target ansible -t hestia:ansible .` the Ansible one, both from the
    repository root.
  - `docker run --rm -v "$PWD/config:/config" hestia check` validates a registry.
  - The image reads `/config/hestia.yml` (`HESTIA_CONFIG_FILE`) and runs `hestia serve`.

### HTTPS with `tailscale serve`

Tailscale can give the node a certificate for `hestia.<tailnet>.ts.net` and terminate
TLS in the sidecar. Enable HTTPS certificates for your tailnet first: in the admin
console, under DNS.

```bash
# Dashboard: https://hestia.<tailnet>.ts.net/
docker compose exec tailscale tailscale serve --bg --https=443 http://127.0.0.1:80
# Proxy (optional): https://hestia.<tailnet>.ts.net:8443/services/<id>/
docker compose exec tailscale tailscale serve --bg --https=8443 http://127.0.0.1:8080
docker compose exec tailscale tailscale serve status
```

The serve setup is saved in `tailscale/state` and survives restarts. `TS_SERVE_CONFIG`
with a mounted JSON file is the declarative alternative; export the current setup with
`tailscale serve status --json`.

The certificate covers the full name only, so `https://hestia/` can't work: use
`https://hestia.<tailnet>.ts.net/`, or `http://hestia/`, which WireGuard already
encrypts between tailnet machines.

- **Management listener.** Uvicorn trusts `X-Forwarded-Proto`/`-For` only from
  `FORWARDED_ALLOW_IPS` (default `127.0.0.1`). That matches `tailscale serve` in the same
  network namespace. Over HTTPS the dashboard uses the `__Host-` session cookie.
  - To stop plain-HTTP access to the dashboard, set
    `HESTIA_ADMIN_HOST=127.0.0.1` in `hestia.env`. Then `tailscale serve` is the only way
    in, and `http://hestia/` stops working.
  - Plain-HTTP clients of the proxy port aren't affected.
- **Proxy listener.** It ignores forwarding headers from every peer unless the peer is
  listed in `HESTIA_TRUSTED_PROXIES`. Set `HESTIA_TRUSTED_PROXIES=127.0.0.1` in
  `hestia.env` so upstreams see the real client address and `https`. Leave it unset if
  nothing on `127.0.0.1` proxies to `:8080`.

## Bare metal

Install the wheel (`just build`, then `uv tool install packages/backend/dist/hestia-*.whl`)
or run from a checkout with `just serve`. Settings come from the environment or `.env`
in the working directory (see `/.env.example`).

- **Bind to the tailnet address, not `0.0.0.0`.**
  - Set `HESTIA_HOST=100.x.y.z` (`tailscale ip -4`). Otherwise both listeners are open on
    every interface of the machine, LAN included.
  - With `tailscale serve` on the same machine, set `HESTIA_ADMIN_HOST=127.0.0.1` and use
    the HTTPS URL for the dashboard.
- **Start after Tailscale.** Binding a tailnet address fails until `tailscaled` has
  assigned it. In a systemd unit:

  ```ini
  [Unit]
  After=tailscaled.service network-online.target
  Wants=tailscaled.service network-online.target

  [Service]
  WorkingDirectory=/srv/hestia          # holds .env and hestia.yml
  ExecStart=/home/hestia/.local/bin/hestia serve
  Restart=on-failure
  RestartSec=5
  User=hestia
  KillSignal=SIGTERM
  TimeoutStopSec=30
  ```

  `After=` doesn't wait for the address itself. `Restart=on-failure` covers a start
  that comes too early.
- Run it as a dedicated user. That user's `~/.ssh` should contain only the key and
  `known_hosts` that Hestia needs.

## Security notes

### Proxied apps share one origin

Every service lives under `http://hestia:8080/services/<id>/`, so all of them share one
browser origin.

- Cookies, `localStorage` and service workers set by one proxied app are visible to
  every other app.
- A script in one app can call the others with the user's cookies.
- Only put apps you trust equally behind the same Hestia. Prefer apps whose auth
  doesn't rely on cookies.
- The dashboard is on a different port, so it is a different origin. Hestia strips its
  own session cookies from proxied traffic in both directions.

### Restrict what the SSH key can do

Hestia runs whatever its commands say, and the API key can change them
(`HESTIA_CONFIG_EDITS`, default `exec`). Limit the damage on the remote side.

1. **Use a dedicated remote user.** Give it only the rights it needs: membership in the
   `docker` group, or `systemctl --user` for its own units.
2. **Pin the key to a wrapper** in that user's `~/.ssh/authorized_keys`:

   ```
   restrict,command="/usr/local/bin/hestia-ssh" ssh-ed25519 AAAA... hestia
   ```

3. **Let the wrapper allow only the exact commands Hestia sends.** The original command
   line arrives in `SSH_ORIGINAL_COMMAND`. Install the wrapper owned by root and not
   writable by the SSH user. Status is a named command here, because the wrapper has to
   turn the container state into the exit codes Hestia reads (0 running, 3 stopped):

   ```sh
   #!/bin/sh
   # /usr/local/bin/hestia-ssh: the only commands Hestia's key may run.
   case "$SSH_ORIGINAL_COMMAND" in
     "docker start whoami" | "docker stop whoami")
       exec $SSH_ORIGINAL_COMMAND ;;   # unquoted on purpose: split into words; exact matches only
     "status whoami")
       case "$(docker inspect -f '{{.State.Running}}' whoami 2>/dev/null)" in
         true) exit 0 ;;
         false) exit 3 ;;
         *) exit 1 ;;
       esac ;;
     *)
       echo "hestia-ssh: not allowed: $SSH_ORIGINAL_COMMAND" >&2
       exit 126 ;;
   esac
   ```

   The matching service in `hestia.yml`:

   ```yaml
   whoami:
     upstream: http://dockerhost:18080
     driver: command
     start:  [ssh, dockerhost, docker, start, whoami]
     stop:   [ssh, dockerhost, docker, stop, whoami]
     status: [ssh, dockerhost, status, whoami]
   ```

4. **Turn config edits down.** If the dashboard should never change commands, set
   `HESTIA_CONFIG_EDITS=routing` (or lower). Commands then change only by hand edits to
   `hestia.yml`.

### Tunnels to loopback-only apps

An app that must not listen beyond loopback on its own host (ComfyUI with
`--tls-keyfile`, no `--listen`) is reached through a `tunnel:` Hestia keeps open
(see the `comfyui` example in `hestia.example.yml`). Hestia restarts the tunnel
when it exits and ends it with the service; the upstream names its local end.

- Use `ssh -N -o BatchMode=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -L
  127.0.0.1:<local>:127.0.0.1:<remote> <host>`: ssh exits (and is restarted)
  instead of running on with a dead forward.
- A tunnel-only key can be limited to forwarding to that one port, in the remote
  `authorized_keys`:

  ```
  restrict,port-forwarding,permitopen="127.0.0.1:7670",command="/bin/false" ssh-ed25519 AAAA... hestia-tunnel
  ```

- **A host the container can't route to** (one behind a VPN on the Docker host,
  say) can still be reached by jumping through a host it can: `ProxyJump` in
  `ssh/config`. A jump host's key needs only `permitopen="<target>:22"`.
- **A self-signed upstream:** paste its certificate as `tls_ca`. Hestia then trusts
  that certificate only, for that service. It must name the host in the upstream
  URL: through a tunnel, `localhost` (or `127.0.0.1` in the URL and the
  certificate). Certificates aren't secrets.
- **Apps that check `Origin` against `Host`** (ComfyUI refuses a browser's POSTs
  and websockets when `Host` is a loopback name and `Origin` differs): set
  `rewrite_origin: true`. Only requests whose `Origin` is Hestia's own are
  rewritten; another site's still reaches the app unchanged and is refused. Set
  `HESTIA_PUBLIC_HOSTS` as well: without it, a DNS-rebinding page (a name pointed at
  Hestia's address) counts as Hestia's own.
- `readiness: tcp` is refused with a tunnel (its local port accepts while the far
  end is down): give the service a `health_path` or a `status` command.

### Docker, local processes and sleeping machines

- **`driver: docker` needs a Docker Engine, and access to one is root on its host.**
  Hestia and everyone who can edit its config (`HESTIA_CONFIG_EDITS=exec`) get that
  access. Options, safest first:
  - keep `driver: command` with a pinned SSH key (above): only the containers you list;
  - put a Docker socket proxy that allows only container inspect, start and stop in
    front of the Engine, and set `docker_host: tcp://<proxy>:2375`. Keep that port on a
    private network: plain TCP has no authentication;
  - mount `/var/run/docker.sock` into the `hestia` service and add the socket's group
    with `group_add`.

  Hestia never creates containers: run `docker compose create` or `docker create` first.
  Set their restart policy to `no` or `unless-stopped`, so that Docker leaves a stopped
  one alone.
- **`driver: process` runs inside the Hestia container here**, with only what the image
  has, and ends whenever Hestia restarts. It is meant for Hestia installed directly on
  the machine. The process's output is in Hestia's log with `HESTIA_LOG_LEVEL=DEBUG`.
- **`wake_on_lan` doesn't work from this Compose setup.** The packet is a LAN broadcast,
  and the sidecar's network (or a tailnet) doesn't carry it. Run Hestia on a host on that
  LAN, or let a machine there send it: `start: [ssh, <lan-host>, wakeonlan, <mac>]`.
- With a `status` command over ssh, a sleeping machine makes ssh exit 255, which reads as
  unknown. Leave `status` out, or add 255 to `stopped_exit_codes` and accept that any
  failed ssh connection then counts as stopped.

### A service on its own port

An app whose pages use root-absolute paths (`comfyui-login` redirects and posts
to `/login`) breaks under `/services/<id>/`. Give it `port: <n>` in `hestia.yml`
and open `http://hestia:<n>/`: Hestia serves it at the root of that port too
(D32), with the same wake page, leases and idle stop. The port opens and closes
with config edits, no restart. In this Compose setup it is on the tailnet like
the proxy port; for HTTPS, add a `tailscale serve` mapping for it as above
(`--https=<other port> http://127.0.0.1:<n>`).

### Host names

A web page can point its own domain name at Hestia's tailnet address (DNS
rebinding) and then read proxied services from a visitor's browser. Set the
names in use and Hestia's proxy refuses all others with 421 (D35):

```sh
HESTIA_PUBLIC_HOSTS=hestia,hestia.<tailnet>.ts.net
```

IP addresses and `localhost` always work. Include every name clients use, also
short names and names in other machines' configuration.

To give each service a host name of its own instead of a port, point a wildcard
DNS record (`*.hestia.example` in your own DNS server, set as a split DNS
resolver in the Tailscale admin console) at Hestia's tailnet address and set
`HESTIA_SERVICE_DOMAIN=hestia.example`. `http://comfyui.hestia.example:8080/`
then serves `comfyui` at the root. MagicDNS itself has no wildcard names.

### Quoting through `ssh`

Hestia runs commands as argv lists without a local shell, but `ssh` is different.

- `ssh` joins all its arguments after the host with spaces into one string.
- The remote user's shell then parses that string again. Quotes that worked locally
  are gone by the time it reaches the remote side.

```yaml
# Broken: the remote shell gets `touch /srv/my file` and creates two files.
start: [ssh, homelab, touch, "/srv/my file"]
# Works: one argument holding a remote command line, quoted for the remote shell.
start: [ssh, homelab, "touch '/srv/my file'"]
```

Rules for remote commands:

- Write anything with spaces, `$`, `;`, `|` or quotes as one argument, quoted for the
  remote shell (the `status` example in `hestia.example.yml` does this).
- Never build remote command lines from untrusted input.
- With a `command=` wrapper, the wrapper sees exactly that joined string in
  `SSH_ORIGINAL_COMMAND`, so match it byte for byte.
