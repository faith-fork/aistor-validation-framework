# Limited credential for the runner

**Status:** created on `cl1miniossl` on 2026-12-26, where every check below gave the expected result. Created on `cl2miniossl` on 2026-12-28 with the current example policy, with the same result.

The framework gets its own user on each cluster, with a different secret on each. It never uses the administrator aliases for tests.

## What the policy allows

[`examples/runner-policy.json`](../../examples/runner-policy.json)

| Statement | Effect |
|---|---|
| `TestBucketsOnly`, `TestObjectsOnly` | Create, read, tag and delete only buckets, and objects in them, whose names start with `avf-` |
| `ReadDeploymentId` | Read server information, to confirm the cluster by its deployment ID. It also shows server names, versions and drives |
| `NoExtraAccessKeys` | Do not create or change access keys, or its own secret. Whether denying `admin:CreateUser` covers its own secret on AIStor is not confirmed |

The policy does not limit the caller's address ([why](../design/execution-and-dependencies.md#one-runner-host-per-cluster)). Anyone who has the secret can use it, so keep it only on the runner host.

The actions are [documented by AIStor](https://docs.min.io/aistor/administration/iam/access/) (read 2026-12-26). That page does not say whether bucket tags at creation need another permission, and the [first probe](../testing/phase-1b-entry-plan.md#result-of-the-first-run) did not settle it.

## Create it

Run on the runner host, once per cluster, **one block at a time**. The last block changes the cluster: it adds one policy and one user.

```sh
CLUSTER=cl1miniossl          # then repeat with cl2miniossl
NAME=avf-runner
DIR=/root/.config/aistor-validation
umask 077; mkdir -p "$DIR"
mc admin policy info "$CLUSTER" "$NAME"
mc admin user info "$CLUSTER" "$NAME"
```

**Stop unless both say "does not exist".** Creating them again would overwrite the policy and the user's secret.

```sh
cat examples/runner-policy.json > "$DIR/$CLUSTER-policy.json"
cat "$DIR/$CLUSTER-policy.json"
```

**Read the policy** before continuing.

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

## Change the policy

When a new framework version needs more permissions, the policy on the cluster must follow [the example](../../examples/runner-policy.json). This changes the cluster, so the owner must approve it first. On `cl1miniossl` the object tag and bucket policy permissions were added this way on 2026-12-26. The multipart upload permissions followed the same day. The five permissions for versions were added on 2026-12-27 (`s3:PutBucketVersioning`, `s3:GetBucketVersioning`, `s3:ListBucketVersions`, `s3:GetObjectVersion`, `s3:DeleteObjectVersion`), which only the `S3-VSN` tests need. `cl2miniossl` has had the whole policy since 2026-12-28. On the same day `cl1miniossl` got what the [replication tests](../testing/bucket-replication-plan.md) need (`s3:GetReplicationConfiguration`, `s3:GetObjectVersionTagging`, `s3:PutObjectVersionTagging`), and the `Deny` that protects the fixed `avf-repl-*` buckets. On both clusters a try to switch on versioning there was refused.

First keep a copy, and look at it:

```sh
CLUSTER=cl1miniossl
NAME=avf-runner
DIR=/root/.config/aistor-validation
umask 077
BEFORE="$DIR/$CLUSTER-policy.before-$(date -u +%Y%m%dT%H%M%SZ).json"
mc admin policy info "$CLUSTER" "$NAME" --json | jq -e .policyInfo.Policy > "$BEFORE" &&
mc admin policy entities "$CLUSTER" --policy "$NAME" &&
diff <(jq -S . "$BEFORE") <(jq -S . examples/runner-policy.json)
```

**Stop unless** only `avf-runner` uses the policy, and the difference is exactly what the owner approved. The order of a list may differ. Then replace the policy, and repeat [the checks above](#check-it):

```sh
test -s "$BEFORE" && mc admin policy create "$CLUSTER" "$NAME" examples/runner-policy.json &&
cat examples/runner-policy.json > "$DIR/$CLUSTER-policy.json"
```

To go back, use the copy: `mc admin policy create "$CLUSTER" "$NAME" "$BEFORE"`. This has not been tried on a cluster.

## Remove it

First reconcile any unfinished run and [export](../guides/operator-guide.md#export-the-evidence) the evidence you need. Both commands require the credential file.

```sh
mc admin user disable "$CLUSTER" "$NAME"      # stops it at once
mc admin user remove "$CLUSTER" "$NAME"
mc admin policy remove "$CLUSTER" "$NAME"
```

Then delete `$CLUSTER.json`, `$CLUSTER-policy.json` and the directory `$CLUSTER-mc` in `/root/.config/aistor-validation`. The first and last contain the secret.
