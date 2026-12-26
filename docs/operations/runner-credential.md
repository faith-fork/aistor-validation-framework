# Limited credential for the runner

**Status: draft.** The owner must approve the commands for each cluster first. On the first lab cluster the policy was accepted, but the address rule refused the runner itself (see below).

The framework gets its own user on each cluster, with a different secret on each. It never uses the administrator aliases for tests.

## What the policy allows

[`examples/runner-policy.json`](../../examples/runner-policy.json)

| Statement | Effect |
|---|---|
| `TestBucketsOnly`, `TestObjectsOnly` | Create, read, tag and delete only buckets, and objects in them, whose names start with `avf-` |
| `ReadDeploymentId` | Read server information, to confirm the cluster by its deployment ID. It also shows server names, versions and drives |
| `NoExtraAccessKeys` | Do not create or change access keys, or its own secret. Whether denying `admin:CreateUser` covers its own secret on AIStor is not confirmed |
| `S3OnlyFromTheRunner`, `AdminOnlyFromTheRunner` | Refuse everything from any address except the runner's |

Before use, `192.0.2.10/32` must be replaced with the runner's address. Do not commit that change: this repository is public.

The actions and `aws:SourceIp` are [documented by AIStor](https://docs.min.io/aistor/administration/iam/access/) (read 2026-12-26). That page does not mention `NotIpAddress`, or say whether bucket tags at creation need another permission. The checks below settle the first; the [Phase 1B probe](../testing/phase-1b-entry-plan.md) settles the second.

## Create it

Run on the runner host, once per cluster, **one block at a time**. The last block changes the cluster: it adds one policy and one user.

```sh
CLUSTER=cl1miniossl          # then repeat with cl2miniossl
RUNNER_IP=<address the cluster sees for the runner>
NAME=avf-runner
DIR=/root/.config/aistor-validation
umask 077; mkdir -p "$DIR"
mc admin policy info "$CLUSTER" "$NAME"
mc admin user info "$CLUSTER" "$NAME"
```

**Stop unless both say "does not exist".** Creating them again would overwrite the policy and the user's secret.

```sh
sed "s#192.0.2.10/32#$RUNNER_IP/32#" examples/runner-policy.json > "$DIR/$CLUSTER-policy.json"
cat "$DIR/$CLUSTER-policy.json"
```

**Read the policy.** Continue only if the address is right.

```sh
# Makes a secret, straight into a private file. If the file already exists, nothing else runs.
( set -C; printf '{"access_key": "%s", "secret_key": "%s"}\n' "$NAME" "$(openssl rand -hex 20)" > "$DIR/$CLUSTER.json" ) &&
mc admin policy create "$CLUSTER" "$NAME" "$DIR/$CLUSTER-policy.json" &&
jq -r '.access_key, .secret_key' "$DIR/$CLUSTER.json" | mc admin user add "$CLUSTER" &&
mc admin policy attach "$CLUSTER" "$NAME" --user "$NAME"
```

## Check it

These requests change nothing. They use a separate `mc` configuration for each cluster, so the administrator aliases are untouched.

```sh
URL=<cluster address, starting with https://>
jq -r '.access_key, .secret_key' "$DIR/$CLUSTER.json" | mc -C "$DIR/$CLUSTER-mc" alias set "avf-$CLUSTER" "$URL"

mc -C "$DIR/$CLUSTER-mc" admin info "avf-$CLUSTER" --json | jq -r .info.deploymentID   # the expected ID
mc -C "$DIR/$CLUSTER-mc" ls "avf-$CLUSTER/avf-does-not-exist"                          # "bucket does not exist"
mc -C "$DIR/$CLUSTER-mc" ls "avf-$CLUSTER/other-does-not-exist"                        # "Access Denied"
mc -C "$DIR/$CLUSTER-mc" admin user list "avf-$CLUSTER"                                # "Access Denied"
```

For the restriction record, show the HTTP status and request ID of `ServerInfo`. Keep the filter: the unfiltered output also contains the signed header.

```sh
mc -C "$DIR/$CLUSTER-mc" --debug admin info "avf-$CLUSTER" --json 2>&1 | grep -aE '^│ (HTTP/[12]|X-Amz-Request-Id)'
```

Then prove the address rule. Repeat the `ServerInfo` check **from another host** with the same credential: it must be denied. Remove the credential from that host afterwards. Save the result as the [restriction record](../design/execution-and-dependencies.md#one-runner-host-per-cluster).

- If everything is denied from the runner too, the cluster sees a different address. This happened on the first lab cluster: a load balancer appears to replace every caller's address with its own. Allowing that address would admit every host behind it, so it does not meet the [runner rule](../design/execution-and-dependencies.md#one-runner-host-per-cluster). Either make the load balancer pass on the real address, or have the owner record an exception.
- By default AIStor trusts forwarded address headers from any proxy, so a caller could fake its address. The [`MINIO_API_TRUSTED_UPSTREAM_PROXIES`](https://docs.min.io/aistor/reference/aistor-server/settings/core/) setting limits that. The address rule prevents accidents; it does not replace keeping the secret private.

## Remove it

```sh
mc admin user disable "$CLUSTER" "$NAME"      # stops it at once
mc admin user remove "$CLUSTER" "$NAME"
mc admin policy remove "$CLUSTER" "$NAME"
```

Then delete `$CLUSTER.json`, `$CLUSTER-policy.json` and the directory `$CLUSTER-mc` in `/root/.config/aistor-validation`. The first and last contain the secret.
