# Deploying on a Raspberry Pi

The app runs as a user service on loopback. [Tailscale](https://tailscale.com) provides HTTPS to your own devices only;
nothing is opened to the internet.

```bash
git clone https://github.com/jorgemira/slowtide ~/slowtide && cd ~/slowtide
uv sync --locked --no-dev
install -m 600 -D .env.example ~/.config/slowtide/env    # then fill it in
set -a; . ~/.config/slowtide/env; set +a
uv run --no-dev python manage.py migrate
uv run --no-dev python manage.py collectstatic --noinput
uv run --no-dev python manage.py createsuperuser

cp deploy/*.service deploy/*.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now slowtide.service slowtide-backup.timer
sudo tailscale serve --bg --https=8443 http://127.0.0.1:8310
```

## Restoring a backup

```bash
systemctl --user stop slowtide
cd ~/.local/share/slowtide && mkdir -p replaced && mv slowtide.sqlite3* replaced/
gunzip -c backups/slowtide-YYYYMMDD-HHMMSS.sqlite3.gz > slowtide.sqlite3
systemctl --user start slowtide
```

## Encrypted off-site backups

Create a key pair somewhere other than the Pi (`age-keygen -o slowtide-key.txt`), keep the file in a password manager and
put only its public key in `SLOWTIDE_AGE_RECIPIENT`. Create an rclone remote called `slowtide`; for Google Drive choose
the `drive.file` scope, which limits it to files it created. Each nightly backup is then encrypted, uploaded and compared
by checksum. The app's *More* page warns when the last verified upload is over three days old.

To restore, decrypt first and continue as above: `age -d -i slowtide-key.txt -o backup.sqlite3.gz FILE.age`

## Weekly email

Fill in the `SLOWTIDE_SMTP_*` values, switch the email on in *More → Settings*, and enable `slowtide-weekly.timer`.
`manage.py weekly_email --dry-run` prints it without sending. Each week is sent at most once, and not at all if you
were away or logged nothing.
