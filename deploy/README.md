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
