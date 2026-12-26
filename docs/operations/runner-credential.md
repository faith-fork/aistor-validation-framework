# Limited credential for the runner

**Status: draft.** Nothing here has been run on a cluster. The owner must approve the commands first.

The framework gets its own user on each cluster, with a different secret on each. It never uses the administrator aliases for tests.

## What the policy allows

[`examples/runner-policy.json`](../../examples/runner-policy.json)

| Statement | Effect |
|---|---|
| `TestBucketsOnly`, `TestObjectsOnly` | Create, read, tag and delete only buckets, and objects in them, whose names start with `avf-` |
| `ReadDeploymentId` | Read server information, to confirm the cluster by its deployment ID. It also shows server names, versions and drives |
| `NoExtraAccessKeys` | Do not create or change access keys |
| `S3OnlyFromTheRunner`, `AdminOnlyFromTheRunner` | Refuse everything from any address except the runner's |

Before use, `192.0.2.10/32` must be replaced with the runner's address. Do not commit that change: this repository is public.

The actions and `aws:SourceIp` are [documented by AIStor](https://docs.min.io/aistor/administration/iam/access/) (read 2026-12-26). That page does not mention `NotIpAddress`, or say whether bucket tags at creation need another permission. The checks below settle the first; the [Phase 1B probe](../testing/phase-1b-entry-plan.md) settles the second.

## Create it

Run on the runner host, once per cluster. These commands **change the cluster**: they add one policy and one user.

```sh
CLUSTER=cl1miniossl          # then repeat with cl2miniossl
RUNNER_IP=<runner address>
NAME=avf-runner
DIR=/root/.config/aistor-validation
umask 077; mkdir -p "$DIR"

# 1. Both must say "does not exist". Otherwise stop: the next steps would overwrite them.
mc admin policy info "$CLUSTER" "$NAME"
mc admin user info "$CLUSTER" "$NAME"

# 2. Fill in the address, then read the result before continuing.
sed "s#192.0.2.10/32#$RUNNER_IP/32#" examples/runner-policy.json > "$DIR/$CLUSTER-policy.json"
cat "$DIR/$CLUSTER-policy.json"

# 3. Make a secret. It goes straight into a private file and is not displayed.
( set -C; printf '{"access_key": "%s", "secret_key": "%s"}\n' "$NAME" "$(openssl rand -hex 20)" > "$DIR/$CLUSTER.json" )

# 4. Create the policy and the user, then connect them.
mc admin policy create "$CLUSTER" "$NAME" "$DIR/$CLUSTER-policy.json"
jq -r '.access_key, .secret_key' "$DIR/$CLUSTER.json" | mc admin user add "$CLUSTER"
mc admin policy attach "$CLUSTER" "$NAME" --user "$NAME"
```

## Check it

These requests change nothing. They use a separate `mc` configuration, so the administrator aliases are untouched.

```sh
URL=<cluster address, starting with https://>
jq -r '.access_key, .secret_key' "$DIR/$CLUSTER.json" | mc -C "$DIR/mc" alias set "avf-$CLUSTER" "$URL"

mc -C "$DIR/mc" admin info "avf-$CLUSTER" --json | jq -r .info.deploymentID   # the expected ID
mc -C "$DIR/mc" ls "avf-$CLUSTER/avf-does-not-exist"                          # "bucket does not exist"
mc -C "$DIR/mc" ls "avf-$CLUSTER/other-does-not-exist"                        # "Access Denied"
mc -C "$DIR/mc" admin user list "avf-$CLUSTER"                                # "Access Denied"
```

Then prove the address rule. Repeat the first two checks **from another host** with the same credential: both must be denied. Remove the credential from that host afterwards. Save the result as the [restriction record](../design/execution-and-dependencies.md#one-runner-host-per-cluster).

- If everything is denied from the runner too, the cluster sees a different address, for example a load balancer's. Do not widen the rule; find out which address it sees.
- By default AIStor trusts forwarded address headers from any proxy, so a caller could fake its address. The [`MINIO_API_TRUSTED_UPSTREAM_PROXIES`](https://docs.min.io/aistor/reference/aistor-server/settings/core/) setting limits that. The address rule prevents accidents; it does not replace keeping the secret private.

## Remove it

```sh
mc admin user disable "$CLUSTER" "$NAME"      # stops it at once
mc admin user remove "$CLUSTER" "$NAME"
mc admin policy remove "$CLUSTER" "$NAME"
```

Then delete the files for that cluster in `/root/.config/aistor-validation`.
