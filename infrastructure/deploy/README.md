# Deployment to EC2

GitHub Actions installs the API on a server with these files. The full guides are the Word documents in `docs/GitHub_Actions_CICD/` of the workspace; this page is what you need next to the code.

```text
merge to main ─▶ CI ─▶ image sha-<commit> in ECR ─▶ staging server ─▶ checks from outside
                                                         │
Actions > Production > Run workflow ─▶ a person approves ─▶ same image ─▶ production server ─▶ tag v1.2.0
```

| File | Runs on | Purpose |
|---|---|---|
| `deploy.sh` | server | Installs one image: backup, migration, new containers, health check, automatic return to the previous version |
| `docker-compose.server.yml` | server | `api`, `worker` and Caddy (HTTPS). The database is Supabase. |
| `send_to_server.sh` | GitHub | Starts `deploy.sh` through AWS Systems Manager. No SSH, no open port 22. |
| `verify.sh` | GitHub or your PC | Checks a running API from outside |
| `rehearsal.sh` | GitHub or a Linux PC | Tries `deploy.sh` with a throwaway database: first install, broken version, rollback, restore |
| `bootstrap-server.sh` | server | Prepares a new Amazon Linux 2023 server, once |
| `iam/` | AWS | Policies. Replace `ACCOUNT_ID` and `ENVIRONMENT`. |

## Settings of the app

They are in AWS Parameter Store, never in GitHub: one parameter per variable of `.env.example`, type SecureString, under `/field-service/staging/` or `/field-service/production/`.

- Required: `DATABASE_URL`, `JWT_SECRET_KEY`, `CORS_ORIGINS`, `PUBLIC_APP_URL`.
- Usual: `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`.
- Push notifications: `FIREBASE_SERVICE_ACCOUNT_JSON`, the whole JSON file. It switches push on by itself.
- Set by `deploy.sh`, do not add: `APP_ENV`, `APP_VERSION`, `LOG_FORMAT`.

`DATABASE_URL` is the Supabase **session pooler** (port 5432), because EC2 usually has no IPv6:
`postgresql+asyncpg://postgres.<project>:<password>@<pooler host>:5432/postgres?ssl=require`

A changed parameter is used from the next deployment on. To apply it now: Actions > Staging > Run workflow, or for production Actions > Rollback with the version that is running.

## The first administrator

A new database has no users. After the first deployment, on the server:

```bash
docker exec -it field-service-api python -m scripts.create_admin
```

It works once. Everybody else is added or approved in the app.

## Migrations and rollback

A rollback brings back the program, never the database. So every migration must also work with the previous version of the program: first add, and remove only in a later release ("expand, then contract").

After a rollback over a migration, `/api/v1/health/ready` answers 503 with `"migrations": "pending"`, because it wants the database to be exactly on its own migration. The API works. `deploy.sh` and `verify.sh` know this and check the database part instead. An uptime monitor should therefore watch `/api/v1/health/live`.

## On the server

Connect with Systems Manager > Session Manager in the AWS console, then `sudo -i`.

```bash
cat /opt/field-service/state/history.log          # every deployment and its result
docker ps                                         # should show api, worker, caddy
docker logs --tail 100 field-service-api
ls -l /opt/field-service/backups                  # the last 7 backups, made before each migration
```

### The API is down

`deploy.sh` returns to the previous version by itself. If it reports that this failed too:

1. `docker logs --tail 100 field-service-api` shows why it does not start. Usually it is a wrong parameter or an unreachable database.
2. Correct the parameter, then run Actions > Rollback with the last good version.
3. If GitHub or Systems Manager cannot be used, start the last good release by hand:

   ```bash
   cd /opt/field-service/releases && ls                  # choose the folder of the last good release
   cd <folder>
   docker compose --env-file compose.env -f docker-compose.server.yml up -d api worker caddy
   ```

### Restore a backup

The rehearsal runs this command from here, so keep it in this form. It replaces the current data and loses everything entered since the backup. Try it on staging first, and stop the app before: `docker stop field-service-api field-service-worker`.

```bash
cd "/opt/field-service/releases/$(cat /opt/field-service/state/current)"
docker compose --env-file compose.env -f docker-compose.server.yml run --rm --entrypoint sh backup \
  -c 'pg_restore --clean --if-exists --no-owner --single-transaction --dbname "$BACKUP_DATABASE_URL" /backups/<file>.dump'
```

The backups are on the server itself. Copy them elsewhere too: the free Supabase plan makes none.
