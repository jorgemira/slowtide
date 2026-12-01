# Deploying on a Raspberry Pi

The app is built to be reachable from the internet through [Tailscale Funnel](https://tailscale.com/docs/features/tailscale-funnel)
without trusting it with the rest of the machine:

- The web process runs as its own user with **no network access**. Requests arrive over a Unix socket.
- Code and virtualenv belong to root. The web process can only write its database directory.
- Mail and cloud credentials belong to separate jobs, in files the web process cannot see.
- Two-step sign-in is mandatory, guessing is limited, and new devices are announced by email.
- Django patch releases install themselves, are tried first and rolled back if the app stops answering.

| Path | Owner | Contents |
|---|---|---|
| `/opt/slowtide/app`, `/opt/slowtide/venv` | root | code and packages |
| `/etc/slowtide/web.env`, `jobs.env` | root, 600 | settings; mail and backup settings |
| `/var/lib/slowtide` | slowtide | database and local backups |
| `/var/lib/slowtide-jobs` | slowtide-jobs | rclone configuration |

`deploy.sh COMMIT` updates the app, `slowtide-manage COMMAND` runs a management command, both as root.
Set up two-step sign-in **before** running `tailscale funnel --bg --https=8443 unix:/run/slowtide/web.sock`.

## Lost phone and recovery codes

`sudo slowtide-manage reset_two_step NAME`, after `sudo tailscale funnel --https=8443 off`.

## Encrypted off-site backups

Create a key pair somewhere other than the server (`age-keygen -o slowtide-key.txt`) and put only its public key in
`SLOWTIDE_AGE_RECIPIENT`. The rclone remote is called `slowtide`; for Google Drive use the `drive.file` scope.

## Restoring

```bash
age -d -i slowtide-key.txt -o backup.sqlite3.gz FILE.age     # only for off-site copies
sudo systemctl stop slowtide
cd /var/lib/slowtide && sudo mkdir replaced && sudo mv slowtide.sqlite3* replaced/
gunzip -c backup.sqlite3.gz | sudo tee slowtide.sqlite3 > /dev/null
sudo chown slowtide:slowtide slowtide.sqlite3 && sudo chmod 660 slowtide.sqlite3
sudo systemctl start slowtide
```
