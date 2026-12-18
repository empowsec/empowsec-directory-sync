# Linux cron

```bash
sudo useradd --system --home /var/lib/empowsec-directory-sync --shell /usr/sbin/nologin empowsec-sync
sudo mkdir -p /opt/empowsec-directory-sync /etc/empowsec-directory-sync /var/lib/empowsec-directory-sync
sudo python3 -m venv /opt/empowsec-directory-sync/.venv
sudo /opt/empowsec-directory-sync/.venv/bin/pip install \
  "empowsec @ git+https://github.com/empowsec/empowsec-python@v0.1.0" \
  "empowsec-directory-sync @ git+https://github.com/empowsec/empowsec-directory-sync@v0.1.0"
sudo cp run-sync.sh /opt/empowsec-directory-sync/ && sudo chmod 755 /opt/empowsec-directory-sync/run-sync.sh
sudo cp sync.yaml /etc/empowsec-directory-sync/sync.yaml
sudo install -m 600 -o empowsec-sync /dev/null /etc/empowsec-directory-sync/env   # then add the secrets
sudo chown -R empowsec-sync /var/lib/empowsec-directory-sync
sudo cp empowsec-directory-sync.cron /etc/cron.d/empowsec-directory-sync
```

With a `state_file`, put it under `/var/lib/empowsec-directory-sync`. On systems with systemd you can
use a timer unit instead of cron; the script stays the same.
