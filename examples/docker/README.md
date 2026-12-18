# Docker

The image runs as an unprivileged user (UID 10001) on a pinned `python:3.13-slim` base, with
`ENTRYPOINT ["empowsec-directory-sync"]` and `plan` as the default command. The configuration is read
from `/config/sync.yaml` (`EMPOWSEC_SYNC_CONFIG`); `/data` is the place for reports and the state
file (make it writable for UID 10001).

Build (from the repository root):

```bash
docker build -t empowsec-directory-sync:0.1.0 .
```

Multi-arch (`linux/amd64` and `linux/arm64`, for example for a registry of your own):

```bash
docker buildx create --use
docker buildx build --platform linux/amd64,linux/arm64 -t registry.example.com/empowsec-directory-sync:0.1.0 --push .
```

Until the EmpowSec Python client is on PyPI, the build installs it from its GitHub release
(`EMPOWSEC_CLIENT` build argument); afterwards pass `--build-arg EMPOWSEC_CLIENT="empowsec>=0.1.0,<0.2"`.

Run with Docker secrets: see [compose.yaml](compose.yaml). With plain `docker run`, pass the secrets
as environment variables (`-e EMPOWSEC_API_KEY`) or mount files and set the `_FILE` variables.
Kubernetes: a `CronJob` with the secrets mounted from a `Secret` works the same way.
