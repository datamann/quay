# Quay on Dokploy (testing)

This branch is based on the official `v3.16.8` tag at commit
`72687dae6551a9e5256195163c52a419b0e46df6`, with Dokploy deployment files added.
It builds Quay 3.16.8 using the release's existing root Dockerfile and identifies
the deployment as `v3.16.8-dokploy`. It
runs one Quay instance, PostgreSQL 16 and Redis 7.4 with named volumes. It uses
local image storage and is intended for testing on one server. Clair scanning
is optional; image builds, repository mirroring, public signup and anonymous
access are disabled.

## Deploy

1. In Dokploy, create a **Docker Compose** service with Git repository
   `https://github.com/datamann/quay.git`, branch `deploy/dokploy-3.16.8`.
   Select **Docker Compose**, rather than
   Docker Stack/Swarm deployment: startup requires Compose dependency conditions.
2. Set Compose Path to `docker-compose.dokploy.yaml`. Keep the repository root
   as the build context. The image includes both frontends and Python dependencies;
   the first build needs network access, disk space and several GB of free RAM.
3. Copy the variables from [`.env.example`](.env.example) into Dokploy's
   **Environment** tab. Set `QUAY_HOSTNAME` to your DNS name, without `https://`,
   a port or a path. Generate a different value for each of the three secrets:

   ```sh
   python -c "import secrets; print(secrets.token_hex(32))"
   ```

   Store these values securely and retain them across deployments. Changing
   `QUAY_DB_PASSWORD` does not update an existing PostgreSQL user's password.
   The entrypoint rejects changes to a persisted database encryption key.
4. Point the domain's DNS record at the Dokploy server. Under **Domains**, add
   that same hostname to service `quay`, container port **8080**, path `/`, with
   HTTPS and a Let's Encrypt certificate. The upstream connection is **HTTP**;
   Dokploy terminates TLS. Use a dedicated hostname for the registry.
5. For the first deployment only, set `QUAY_USER_INITIALIZE=true`. Deploy and
   wait for Quay to become healthy. The database extension `pg_trgm` is installed
   before Quay performs its standard database migrations. Configuration validation
   remains enabled.
6. Initialize the admin before sharing the registry. Run this from PowerShell,
   replacing the hostname and matching `QUAY_ADMIN_USER`:

   ```powershell
   $credential = Get-Credential -UserName quayadmin -Message 'Choose the initial Quay admin password'
   $body = @{
       username = $credential.UserName
       password = $credential.GetNetworkCredential().Password
       email = 'admin@example.com'
   } | ConvertTo-Json
   Invoke-RestMethod -Method Post -Uri 'https://registry.example.com/api/v1/user/initialize' -ContentType 'application/json' -Body $body | Select-Object username
   Remove-Variable body,credential
   ```

   This endpoint works only when the database has no users. The first account is
   a superuser because its name matches `QUAY_ADMIN_USER`. Set
   `QUAY_USER_INITIALIZE=false` immediately afterwards and redeploy.
7. Log in to the web UI. Additional users can be created through the superuser UI.

No host ports are published for Quay, PostgreSQL or Redis. Dokploy attaches its
proxy network to `quay` when the domain is configured. No repository bind mounts
or Dokploy file mounts are required. The generated `config.yaml` is JSON, which
is valid YAML, and is refreshed from the environment on each container start.
Manage settings through these variables and the entrypoint rather than editing
the generated file manually.

## Connect an existing Clair v4 deployment

The entrypoint reads these variables from Dokploy's **Environment** tab:

```dotenv
FEATURE_SECURITY_SCANNER=true
SECURITY_SCANNER_V4_ENDPOINT=http://clair:6060
SECURITY_SCANNER_V4_PSK=<existing-base64-PSK-from-Clair>
FEATURE_SECURITY_NOTIFICATIONS=false
```

Replace the example endpoint with Clair's reachable HTTP API address and actual
port. `clair` resolves only if that is its service name/network alias and the
containers share a Docker network. Separate Dokploy deployments may need a
shared network or a reachable HTTPS endpoint. Do not use Clair's introspection
or metrics port. Quay 3.16.8 sends JWT issuer `quay`, so Clair must allow
`auth.psk.iss: ["quay"]`. Use the same base64 PSK as `auth.psk.key`; the entrypoint
checks its format but cannot verify that it matches the running Clair service.

Keep the existing Quay database password and encryption keys. Redeploy Quay from
this branch after saving the variables; merely restarting an older image does
not install the updated entrypoint. Configuration is regenerated on every start,
so changing only the generated `config.yaml` will not survive redeployment.

Clair must also be able to reach Quay's public HTTPS hostname to download image
layers with this LocalStorage setup, and its matcher/updaters must have access
to vulnerability data. This Compose file connects to an existing Clair service;
it does not create Clair or its database.

Enable `FEATURE_SECURITY_NOTIFICATIONS=true` only when Clair's notifier webhook
is configured to deliver to `https://<quay-hostname>/secscan/notification`, with a
callback URL pointing to Clair's `/notifier/api/v1/notification` endpoint that
Quay can reach. Notifications are optional for basic indexing and reports.

Verify the runtime feature after redeployment (replace the hostname):

```sh
curl -fsS https://registry.example.com/config \
  | python3 -c 'import json,sys; print(json.load(sys.stdin).get("features", {}).get("SECURITY_SCANNER"))'
```

It must print `True`. Reload the Quay browser page and open **Tags**; the
**Security** column should now appear. A feature flag or healthy Clair container
alone does not prove scanning works: verify an image reaches `scanned` and has a
package/vulnerability report. First-time vulnerability data imports may take time.

## Verify on the server

Before the first deployment, validate the Compose model with the configured
environment. Do not share rendered configuration output containing secrets:

```sh
docker compose -f docker-compose.dokploy.yaml config --quiet
```

After deployment, verify the UI and API from your workstation:

```sh
curl --fail https://registry.example.com/health/endtoend
curl -i https://registry.example.com/v2/
docker login registry.example.com
docker pull busybox:1.37
docker tag busybox:1.37 registry.example.com/quayadmin/smoke:initial
docker push registry.example.com/quayadmin/smoke:initial
docker image rm registry.example.com/quayadmin/smoke:initial
docker pull registry.example.com/quayadmin/smoke:initial
```

The authenticated registry returns a `401` challenge for an unauthenticated
`/v2/` request; this is expected. Check the `WWW-Authenticate` header uses the
public HTTPS hostname. Redeploy once and repeat login/pull to verify persistence.
If repository creation on push is disabled, create private repository
`quayadmin/smoke` in the UI first.

Back up PostgreSQL, `quay-storage`, `quay-config` and the deployment secrets
together before changing the source version. Do not delete volumes when
redeploying. Keep one Quay replica with this local storage setup.

## Release baseline

Checked on 2026-12-07 against the supplied sibling directory `quay-3.16.8` and
[GitHub's latest release](https://github.com/quay/quay/releases/tag/v3.16.8).
GitHub reports v3.16.8 as the latest published release, published 2026-12-07;
the supplied changelog dates its release section 2026-11-27.

The source checkout inspected before adding this deployment was `master` at
`1115ba08`. Comparing its 3,616 tracked files with the supplied directory,
normalizing CRLF/LF, found 2,302 identical files, 673 different files and 641
paths absent from the release directory. This is a local file comparison,
not verification that the supplied directory is an unmodified release archive.

The Dockerfile, entrypoint, application configuration, Python requirements and
React package manifest differ. Sixteen migration files in this checkout are
absent from the supplied release. The migration startup script and PostgreSQL
extension bootstrap are identical. Selected release dependency pins already
match this checkout: Authlib 1.9.1, msgpack 1.2.3, pyasn1 0.6.5, azure-core
1.38.0, boto3 1.43.0 and botocore 1.43.117. This is not a vulnerability scan.

**This deployment branch uses the official 3.16.8 source, not master.** The
comparison above documents why the deployment was moved to the release tag.
Only the deployment files and secret ignore rules are added to that tag; Quay's
application code and release Dockerfile are unchanged. Use fresh test volumes,
especially if you previously ran master. A public manifest lookup for
`quay.io/projectquay/quay:v3.16.8` returned HTTP 404 during preparation, so this
setup does not depend on that image tag.

## Local validation

```sh
python -m unittest discover -s deploy/dokploy/test -v
```

The standalone tests cover invalid inputs, special characters in database
passwords, initialization defaults, persisted keys, safe configuration
replacement, and enabling Clair across redeployments. The Compose model was validated with the official Docker Compose
v5.8.1 client, including rejection of missing required inputs. Docker/Podman
engines were unavailable on the preparation workstation; image build, upstream
online configuration validation, migrations and the push/pull checks above
must still run on the Dokploy server.

References: [Dokploy Compose](https://docs.dokploy.com/docs/core/docker-compose),
[domain routing](https://docs.dokploy.com/docs/core/docker-compose/domains),
[Quay configuration](https://docs.projectquay.io/config_quay.html).
