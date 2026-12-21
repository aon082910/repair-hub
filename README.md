# Repair-Hub

A self-hosted repair reference and shop manager. Keep vehicles, repair guides with photos, wiring diagrams, a trouble-code lookup, and customers, work orders and invoices in one place. Your data stays on your own hardware.

It starts as a blank system you fill in yourself. The only content included is about 140 generic OBD-II trouble codes. It doesn't copy anyone's paid service data, though you can save a link to your own ALLDATA subscription on a vehicle page.

Handy bits:

- **Vehicle pages** with tabs for guides, diagrams, and live NHTSA recalls and complaints.
- **Free guide search** through iFixit's open guides.
- **Shop tools** for customers, work orders and invoices, with scheduled backups built in.

Image: [allornothing/repair-hub](https://hub.docker.com/r/allornothing/repair-hub) · Source: [aon082910/repair-hub](https://github.com/aon082910/repair-hub)

## Install

**Unraid:** search **Repair-Hub** in Apps, or add the template from [AoN-Unraid-Apps](https://github.com/aon082910/AoN-Unraid-Apps).

**Docker** (PC or server with an Intel or AMD processor, or a Raspberry Pi 4 or 5 with a 64-bit system):

```bash
docker run -d --name repair-hub -p 8080:8000 \
  -e PUID=99 -e PGID=100 -e TZ=Etc/UTC \
  -v /mnt/user/appdata/repair-hub:/config \
  allornothing/repair-hub:latest
```

## First login

There is no default password. Open `http://<server>:8080/` from your home network. The page asks for a setup code, which is in the container's log (Unraid: click the icon, then **Logs**), and lets you choose the password for the first account, `aon0829`. To use another name, set `AUTH_USERNAME` before the first start.

Forgot the password? `docker exec repair-hub repair-hub reset-password` clears it, along with that account's sessions and two-factor setup. A new setup code then appears in the log. Other accounts are not touched.

## Settings

| Setting | Default | What it's for |
|---|---|---|
| Port | `8080` → `8000` | Web UI |
| `/config` | `/mnt/user/appdata/repair-hub` | Database, uploads and key files. Back this folder up and you've backed up everything |
| `AUTH_USERNAME` | `aon0829` | Name of the first account. Only used when there are no accounts yet |
| `TRUSTED_PROXIES` | empty | Addresses of your reverse proxies or tunnels (IPs or ranges, comma separated) that send `X-Forwarded-For`. See below |
| `CORS_ORIGINS` | empty | Other sites that may send changes, as full addresses such as `https://phone.example.com`. Rarely needed |
| `DJANGO_SECRET_KEY` | generated | Signs sessions. If unset, a random key is created once and saved as `/config/secret_key` |
| `DJANGO_SECURE_COOKIES` | `false` | Set `true` when served over HTTPS by a proxy that is not in `TRUSTED_PROXIES` |
| `BACKUP_INTERVAL_HOURS` | `24` | Automatic backups, keeping `BACKUP_RETENTION_COUNT` (14) |

If you see a `Bad Request (400)` page, add the address in your browser to `DJANGO_ALLOWED_HOSTS`.

## Sign-in and security

- **Wrong passwords** are limited: 10 tries in 15 minutes for one name from one address, 50 for one address over all names. Behind a reverse proxy or tunnel, set `TRUSTED_PROXIES`. Without it every visitor seems to come from the proxy, so 50 wrong tries by anyone block sign-in for everyone for up to 15 minutes.
- **Two-factor** (menu: Two-Factor Auth) works with any authenticator app and gives you 10 backup codes. Someone who lost both can have it turned off by a superuser under **Admin, Two factor credentials**.
- **Backups:** authenticator secrets are encrypted with `/config/signin.key`. The JSON backups do not include that file, so keep a copy of it. If it is lost, sign in with a backup code and set up two-factor again.
- New passwords need 12 characters or more.

## Updating from 1.3.0 or older

Back up `/config` first: an older version cannot read the database after the update. Accounts, passwords and two-factor setups are kept. Everyone signs in once more, and accounts with two-factor are asked to make backup codes.

`DJANGO_SUPERUSER_PASSWORD` is no longer used. If your password is still the one in that variable, change it under **Admin, Change password**, then remove the variable. The log reminds you at every start.

## Help

[Open an issue](https://github.com/aon082910/repair-hub/issues).
