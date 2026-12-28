# Set up one-way replication by hand

**Status:** written for the owner's review on 2026-12-28. **All seven parts were done** on the same day; the owner did part 5. Every check gave the expected result, except for [two things in part 6](#what-part-6-showed). The removal was not tried. The options were checked against the help of `mc` `RELEASE.2026-09-19T15-24-59Z` and the AIStor pages linked below, read on 2026-12-28.

These commands prepare what the [replication tests](../testing/bucket-replication-plan.md) need. Each part changes a cluster, so each needs the owner's go-ahead. Run the parts in this order, **one block at a time**, as root on the runner host and from the repository. The aliases `cl1miniossl` and `cl2miniossl` are the administrator's.

| Part | Cluster | Adds or changes |
|---|---|---|
| [1](#1-prepare-cl2miniossl) | `cl2miniossl` | User and policy `avf-runner`, four tenant users and policies |
| [2](#2-update-avf-runner-on-cl1miniossl) | `cl1miniossl` | Policy `avf-runner`: three more permissions and one `Deny` |
| [3](#3-create-the-fixed-buckets) | both | Bucket `avf-repl-oneway` |
| [4](#4-create-the-user-that-delivers-the-copies) | `cl2miniossl` | User and policy `avf-replica` |
| [5](#5-check-the-way-between-the-clusters) | none | Only reads |
| [6](#6-create-the-rule) | `cl1miniossl` | One rule, and the stored password of `avf-replica` |
| [7](#7-write-the-profile) | none | A private file |

## 1. Prepare `cl2miniossl`

*Done on 2026-12-28:* 24 of 26 tests passed, and two showed the known differences ([result](../testing/core-s3-plan.md#result-on-the-second-cluster)).

First, the owner confirms that nothing on `cl2miniossl` must be kept. Then:

1. Create `avf-runner` with [these commands](runner-credential.md#create-it) and `CLUSTER=cl2miniossl`, and [check it](runner-credential.md#check-it). The example policy already has everything the replication tests need.
2. Create the four tenant users with [these commands](../testing/tenant-isolation-plan.md#set-up-the-users) and `CLUSTER=cl2miniossl`.
3. Write a profile for `cl2miniossl` alone, attest it, and run all existing tests there. This also gives the ownership probe that part 7 needs.

## 2. Update `avf-runner` on `cl1miniossl`

Do this **before part 3**: until then `avf-runner` could change or delete the fixed bucket.

Follow [change the policy](runner-credential.md#change-the-policy) with `CLUSTER=cl1miniossl`. The difference must be exactly this:

- three more permissions: `s3:GetReplicationConfiguration`, `s3:GetObjectVersionTagging`, `s3:PutObjectVersionTagging`
- the new statement `FixedBucketsStay`

## 3. Create the fixed buckets

```sh
for CLUSTER in cl1miniossl cl2miniossl; do mc ls "$CLUSTER/avf-repl-oneway"; done
```

**Stop unless both say that the bucket does not exist.**

```sh
for CLUSTER in cl1miniossl cl2miniossl; do
  mc mb --with-versioning "$CLUSTER/avf-repl-oneway" &&
  mc tag set "$CLUSTER/avf-repl-oneway" "avf-fixed-bucket=replication" || break
done
```

Check both. The last command tries, as `avf-runner`, to switch on versioning, which is on already. It must be refused:

```sh
DIR=/root/.config/aistor-validation
for CLUSTER in cl1miniossl cl2miniossl; do
  mc version info "$CLUSTER/avf-repl-oneway"                                          # enabled
  mc tag list "$CLUSTER/avf-repl-oneway"                                              # avf-fixed-bucket: replication
  mc -C "$DIR/$CLUSTER-mc" version enable "avf-$CLUSTER/avf-repl-oneway"              # "Access Denied"
done
```

**Stop if the last one is not refused.** The `Deny` then does not work, and `avf-runner` could delete the bucket.

## 4. Create the user that delivers the copies

`cl1miniossl` logs in to `cl2miniossl` as `avf-replica`. [Its policy](../../examples/replication-policies/avf-replica.json) reaches only `avf-repl-*` buckets.

```sh
NAME=avf-replica
DIR=/root/.config/aistor-validation
umask 077
mc admin policy info cl2miniossl "$NAME"
mc admin user info cl2miniossl "$NAME"
```

**Stop unless both say "does not exist".** Read the policy file, then:

```sh
( set -C; printf '{"access_key": "%s", "secret_key": "%s"}\n' "$NAME" "$(openssl rand -hex 20)" > "$DIR/cl2miniossl-$NAME.json" ) &&
mc admin policy create cl2miniossl "$NAME" examples/replication-policies/avf-replica.json &&
jq -r '.access_key, .secret_key' "$DIR/cl2miniossl-$NAME.json" | mc admin user add cl2miniossl &&
mc admin policy attach cl2miniossl "$NAME" --user "$NAME"
```

## 5. Check the way between the clusters

The servers of `cl1miniossl` send the copies themselves. The runner's network block does not cover that. On **each server of `cl1miniossl`**, with the name of `cl2miniossl` that part 6 uses:

```sh
HOST=<name of cl2miniossl, without https:// and port>
PORT=<port>
getent ahostsv4 "$HOST"                                                       # only private addresses
curl -sS -o /dev/null -w '%{http_code}\n' "https://$HOST:$PORT/minio/health/live"   # 200
```

**Stop if an address is public**: test data would leave the network. A certificate error means that this server does not trust the certificate of `cl2miniossl`. Then add its CA; do not switch the check off. `curl` uses the server's own list of CAs and AIStor may use another, so only part 6 shows for certain that AIStor trusts it.

## 6. Create the rule

The rule stores a login for `cl2miniossl` on `cl1miniossl`. `mc` accepts [an alias or a login](https://docs.min.io/aistor/reference/cli/mc-replicate/mc-replicate-add/) as the target. A login in the command would be visible to other users of the host. The page does not say which password is stored if an alias is given.

**So never use the alias `cl2miniossl` here: it is the administrator's.** Use a temporary alias that knows only `avf-replica`:

```sh
DIR=/root/.config/aistor-validation
URL=<address of cl2miniossl, starting with https://>
jq -r '.access_key, .secret_key' "$DIR/cl2miniossl-avf-replica.json" | mc alias set avf-replica-cl2 "$URL"
mc ls avf-replica-cl2/avf-repl-oneway                                               # empty, no error
mc ls avf-replica-cl2/other-does-not-exist                                    # "Access Denied"
mc replicate ls cl1miniossl/avf-repl-oneway                                         # no rule
mc replicate ls cl2miniossl/avf-repl-oneway                                         # no rule
```

**Stop unless all four are as expected.** Then:

```sh
mc replicate add cl1miniossl/avf-repl-oneway --remote-bucket avf-replica-cl2/avf-repl-oneway \
  --id avf-oneway --priority 1 --replicate "delete-marker,delete"
```

| Option | Why |
|---|---|
| `delete-marker,delete` | Both kinds of delete are copied, as the owner decided |
| no `existing-objects` | The bucket is empty. The AIStor pages contradict each other about the default, so it is left out openly |
| no `metadata-sync` | For changes made on the copy ([`mc replicate update`](https://docs.min.io/aistor/reference/cli/mc-replicate/mc-replicate-update/) calls it `replica-metadata-sync`), which one-way replication does not have. If a change of tags on `cl1miniossl` is not copied, `REPL-BKT-003` shows it |
| no `--sync` | Copies are sent in the background, the default |

If production will use other options, the tests must use those instead.

Check it, and remove the temporary alias:

```sh
mc replicate export cl1miniossl/avf-repl-oneway                                     # one rule, enabled, no prefix or tags
mc replicate ls cl1miniossl/avf-repl-oneway                                         # the right address and bucket
mc replicate ls cl2miniossl/avf-repl-oneway                                         # still no rule
mc alias remove avf-replica-cl2
```

Do not write a file by hand to try it: the tests refuse a bucket that is not empty.

### What part 6 showed

- The rule has `ReplicaModifications: Enabled`, although `metadata-sync` was not asked for. It concerns changes made on a copy, and `cl2miniossl` has no rule that would send them back. It was left as it is.
- `mc replicate status --targets` lists no target while nothing has been copied. So **it is not shown yet that a copy arrives**; the first replication test will show it.
- `avf-runner` can read the rule, and is still refused when it tries to switch on versioning.

## 7. Write the profile

*Done on 2026-12-28:* the check found both expected clusters, with the same AIStor release.

Write a **new** private file with both clusters and keep the old profiles; unfinished runs need theirs. It needs:

- both clusters, `cl1miniossl` first, each with its own deployment ID, address and `avf-runner` credential file
- `max_object_size_bytes` of at least 6291456
- the block `replication` from [the plan](../testing/bucket-replication-plan.md#what-step-1-covers-so-far). `rule_destination` is `Destination.Bucket` in the output of `mc replicate export`, copied exactly
- an [attestation](../guides/operator-guide.md#attest-a-disposable-environment) for each cluster, added last

Then check both clusters, which only reads:

```sh
.venv/bin/python tools/no_internet.py --profile <profile> -- check-target --profile <profile> \
  --real-cluster cl1miniossl --real-peer cl2miniossl
```

The tests still refuse to run on real clusters until the owner allows them and `on_real_cluster` is set in the code. Each run also needs a passing probe on both clusters and its own [confirmation](../guides/operator-guide.md#confirm-a-high-risk-run).

## Remove it

First reconcile and export every run. Then:

```sh
mc replicate rm --id avf-oneway cl1miniossl/avf-repl-oneway
mc admin user disable cl2miniossl avf-replica                                 # the stored password is useless from here on
mc admin user remove cl2miniossl avf-replica
mc admin policy remove cl2miniossl avf-replica
for CLUSTER in cl1miniossl cl2miniossl; do mc rb "$CLUSTER/avf-repl-oneway"; done     # never with --force
```

[The page about `rm`](https://docs.min.io/aistor/reference/cli/mc-replicate/mc-replicate-rm/) does not say whether the stored login is deleted too. That is why the user is removed as well. Then delete `cl2miniossl-avf-replica.json`, which holds the secret.
