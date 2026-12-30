# Switch on the revocation of temporary logins

**Status:** written for the owner's review on 2026-12-30. Nothing here has been done on a cluster. The commands of parts 2 to 4 were tried only partly, on a [local AIStor server](#what-was-tried-locally).

AIStor can end temporary logins (STS tokens) before they expire, but only if `MINIO_STS_TOKEN_REVOKE` is `on`; [the default is `off`](https://docs.min.io/aistor/reference/aistor-server/settings/iam/sts/). On `cl1miniossl` it is off, so `IAM-TEN-007` [could not test it](../testing/tenant-credentials-plan.md#result-of-iam-ten-007).

**Know before you decide:**

- **It is an environment variable only.** `mc admin config` cannot set it, and it takes effect only when the servers restart. A restart [interrupts running requests](https://docs.min.io/aistor/reference/cli/admin/mc-admin-service/).
- **Every server needs it.** Each server follows its own setting. MinIO also wants [the same environment file on all servers](https://docs.min.io/aistor/installation/linux/install/deploy-aistor-on-red-hat-linux/).
- **It does not help with Keycloak users.** For OpenID users, [an administrator cannot revoke logins](https://docs.min.io/aistor/developers/security-token-service/#token-revocation); only the user can. For built-in and LDAP users an administrator can. This matters for the open Keycloak decision.
- **Not documented:** any effect on speed, whether logins made before the setting was switched on can be revoked, and whether a revoked login works again if it is switched off.

The owner does parts 1 to 3 as root **on every server of `cl1miniossl`**; the framework has no access to them. Part 4 runs on the runner host. Do not restart while a test is running, and expect S3 to be away for a short time.

## 1. Check how the server is started

```sh
systemctl is-active minio
systemctl cat minio | grep -iE '^(#|EnvironmentFile|Environment=MINIO_CONFIG)'
grep -n 'MINIO_STS' /etc/default/minio
sha256sum /etc/default/minio
```

Continue only if, on every server:

- the service is `active` and reads `/etc/default/minio`
- the last `grep` shows no `MINIO_STS_TOKEN_REVOKE` line yet
- the checksum is the same on all servers

**Otherwise stop**: the server is set up in another way, and these steps do not fit. Do not paste the file itself anywhere, because it holds the administrator's password.

## 2. Add the setting

On every server, before any of them restarts:

```sh
cp -p /etc/default/minio /etc/default/minio.before-revoke
printf '\nMINIO_STS_TOKEN_REVOKE=on\n' >> /etc/default/minio
grep -n 'MINIO_STS' /etc/default/minio
sha256sum /etc/default/minio
```

The setting must be there once, and the checksum must again be the same everywhere.

## 3. Restart all servers

Run this on all servers, as close together as you can:

```sh
systemctl restart minio
systemctl is-active minio
```

**Do not use `mc admin service restart` for this.** It reads the file again only if `MINIO_CONFIG_ENV_FILE` [points to it](https://docs.min.io/aistor/reference/aistor-server/settings/core/). Without that, it reported success in the local trial and the setting stayed off.

Do not restart them one by one with long pauses. What a cluster does while its servers disagree was not tried.

## 4. Check it

On the runner host. These commands need the administrator's `mc` alias, and like other `mc` commands they run without the network block. They change nothing:

```sh
mc --json admin info cl1miniossl | python3 -c '
import json, sys
for s in json.load(sys.stdin)["info"]["servers"]:
    print(s["endpoint"], s["state"], (s.get("minio_env_vars") or {}).get("MINIO_STS_TOKEN_REVOKE"))'
mc replicate status cl1miniossl/avf-repl-oneway
```

Every server must be listed, `online` and `on`. Checking by revoking something is not enough: the request reaches only one server.

Then run `IAM-TEN-007` again, with a new confirmation and [as before](../testing/tenant-credentials-plan.md#run-one). Now the report must no longer say "not switched on on this cluster". The S3 error code for a revoked login is not known yet, so the result may be `INCONCLUSIVE` at first.

When everything works, delete the copy on every server, because it holds the password too: `rm /etc/default/minio.before-revoke`.

## Undo it

On every server, then restart all as in part 3:

```sh
sed -i '/^MINIO_STS_TOKEN_REVOKE=/d' /etc/default/minio
```

## What was tried locally

On 2026-12-30 with AIStor `2026-08-07T18-34-35Z`, on the runner host, without a license and without any network. The clusters run a newer release.

| Trial | Result |
|---|---|
| Setting absent | Revoking is refused with `XMinioTokenRevokeNotEnabled` |
| Setting `on` | Revoking succeeds, **even for a user that does not exist**. So its success proves nothing about a user |
| Two separate servers, one with the setting | Each answered according to its own setting |
| Setting added to the file, then `mc admin service restart` | Active only if the server was started with `MINIO_CONFIG_ENV_FILE`; `mc` reported success both times |
| `mc admin info` in JSON | Shows the setting of each server, once it is set |

Not tried: whether a revoked login is really refused (such a server refuses every S3 request), a real cluster of several servers, and `systemctl`.
