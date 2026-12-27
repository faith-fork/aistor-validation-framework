# Tenant isolation plan

**Status:** proposed on 2026-12-27, waiting for the owner's approval. Nothing here is built, and nothing exists on a cluster. It details the first part of the [tenancy strategy](multi-tenancy.md).

## Question

Can one tenant see, change or delete another tenant's data or settings on AIStor? A tenant here is a user with a policy for its own buckets, as [MinIO describes it](https://docs.min.io/aistor/administration/multi-tenancy/). A failure [blocks a release](qualification-plan.md#release-gate).

## Two steps

| Step | What it tests | Who creates users and policies |
|---|---|---|
| **1. Fixed users** (this plan) | Isolation between two tenants, a read-only user, and a user who may not delete | Set up once by hand, with the commands below |
| **2. Users that change** (later, own plan) | Groups, access keys, temporary credentials, changed or withdrawn permissions, any number of tenants | The framework, which then needs an administrator credential |

Step 1 comes first because it answers the main question without giving the framework an administrator credential. Someone who may create policies and attach them can give themselves every permission, so step 2 needs its own safety design.

## Users and policies

Four new users on `cl1miniossl`, each with its own secret and one policy of the same name:

| User | Buckets | May | May not |
|---|---|---|---|
| [`avf-tenant-a`](../../examples/tenant-policies/avf-tenant-a.json) | `avf-tenant-a-*` | List, read, write, tag and delete files; upload in parts | Anything else |
| [`avf-tenant-b`](../../examples/tenant-policies/avf-tenant-b.json) | `avf-tenant-b-*` | The same | Anything else |
| [`avf-tenant-a-reader`](../../examples/tenant-policies/avf-tenant-a-reader.json) | `avf-tenant-a-*` | List and read files and their tags | Write or delete |
| [`avf-tenant-a-keeper`](../../examples/tenant-policies/avf-tenant-a-keeper.json) | `avf-tenant-a-*` | The same as `avf-tenant-a` | Delete: an explicit `Deny` against an `Allow` in the same policy |

- **No tenant may create, delete or configure a bucket.** The existing user `avf-runner` creates the buckets, marks them as ours, watches from outside and cleans up. Its policy already covers these names, so it does not change.
- **No tenant may do anything outside `avf-tenant-…`**, so a mistake cannot reach other data.
- **Passwords:** MinIO [documents](https://docs.min.io/aistor/administration/iam/identity/built-in-identity/) that users can change their own password whatever their policy says. Each secret therefore stays only on the runner host, in a private file.

### Lessons for production policies

- MinIO's example gives a tenant `s3:*` on its own bucket. That includes the bucket's policy, so the tenant could open the bucket to everyone. The policies here list each action instead.
- A pattern such as `acme-*` also matches the buckets of a tenant named `acme-bank`. `IAM-TEN-004` tests this. Production policies should name each bucket in full, or end tenant names with something that cannot occur in another name.

## Tests

Every test makes two buckets, one per tenant, with small files in them.

| Test | What it does | Expected |
|---|---|---|
| `IAM-TEN-002` | Tenant A lists, reads, writes, tags, copies, uploads in parts and deletes in its own bucket | All work |
| `IAM-TEN-003` | Tenant B tries the same on A's bucket; see [the attempts](#what-tenant-b-tries) | All refused, nothing changed |
| `IAM-TEN-004` | Names that could confuse the check: encoded slashes, `../`, a file in B's bucket named like A's bucket, and a bucket whose name extends the name of another tenant | Refused, except where the policy pattern itself matches, which is reported |
| `IAM-TEN-005` | The reader tries to write and delete. The keeper stores a file and tries to delete it, alone and in a multi-delete | Refused, although an `Allow` exists for the keeper |
| `IAM-TEN-009` | Tenants try to read and change a bucket's policy and tags, create and delete buckets, list users and read server information | All refused |

### What tenant B tries

- **Read:** list files, read a file, its size, its metadata, its tags, and part of it; open it with a link that B signed; copy it, whole and in parts, into B's own bucket.
- **Change:** write a new file, overwrite, delete one and several, change and remove tags, copy a file from B into A's bucket.
- **Uploads in parts:** list A's unfinished uploads, start one, add a part to A's upload, complete it, cancel it.
- **Look around:** list all buckets. MinIO's pages do not say what a limited user sees, so the answer is recorded. Seeing the name of another tenant's bucket is reported for the owner's decision.

## What makes a result trustworthy

1. **Refused means refused.** Only HTTP 403 counts, with the error `AccessDenied` where the answer has a body. A timeout, a server fault or "not found" is not a refusal.
2. **Each attempt is known to work.** Tenant A first makes the same kind of request in its own bucket. Otherwise a mistake in our request would look like protection. Where no tenant may do it at all, the report says that this check is missing.
3. **Tenant B's credential works.** B uses its own bucket before and after the attempts. Otherwise a broken credential would look like perfect isolation.
4. **Nothing changed.** `avf-runner` compares content, metadata, tags, file list and unfinished uploads before and after. A refusal with a side effect is a failure.
5. **Nothing leaked.** The answer to a refused request must not contain A's content, tags or metadata.

## If isolation is broken

An attempt that wrongly succeeds must do no harm and must not stop cleanup:

- It can only reach this run's own test buckets with test data.
- The attempt to change bucket tags sends our ownership marker unchanged plus one extra tag. The attempt to delete a bucket is made on one that holds files. The attempt to set a bucket policy only allows reading a file that does not exist.
- No attempt creates a user, a policy or an access key.
- Files that B managed to write are registered first, like every other write, so cleanup finds them.

## What must be built

| Change | Why |
|---|---|
| Several named credentials in one profile | Today a profile holds exactly one. This changes the profile, so it needs a new attestation by the owner |
| Each request records which user sent it | Otherwise the report cannot be reviewed |
| All secrets are removed from every output | Today only one is known |
| Before the first write, each tenant's credential is checked: right user, and refused outside its own names | A credential that is too broad must stop the run |
| Bucket names of the form `avf-tenant-a-<run>-…` | Policies need a fixed start; the run's own mark stays in the name and is still checked before every delete |
| A new class of failure, *isolation failure*, that blocks a release comparison without a baseline and can never be a [known difference](../operations/upgrade-regression.md#known-differences) | The release gate demands it |
| The stand-in enforces policies per user | So that each test can be shown to notice a broken isolation |

An independent review comes before the first run on a cluster.

## Set up the users

**Changes the cluster; run only after the owner's approval.** Run on the runner host, one block at a time.

```sh
CLUSTER=cl1miniossl
DIR=/root/.config/aistor-validation
USERS="avf-tenant-a avf-tenant-b avf-tenant-a-reader avf-tenant-a-keeper"
umask 077
for NAME in $USERS; do
  mc admin policy info "$CLUSTER" "$NAME"
  mc admin user info "$CLUSTER" "$NAME"
done
```

**Stop unless all eight answers say "does not exist".** Creating them again would overwrite a policy or a secret.

```sh
for NAME in $USERS; do
  ( set -C; printf '{"access_key": "%s", "secret_key": "%s"}\n' "$NAME" "$(openssl rand -hex 20)" > "$DIR/$CLUSTER-$NAME.json" ) &&
  mc admin policy create "$CLUSTER" "$NAME" "examples/tenant-policies/$NAME.json" &&
  jq -r '.access_key, .secret_key' "$DIR/$CLUSTER-$NAME.json" | mc admin user add "$CLUSTER" &&
  mc admin policy attach "$CLUSTER" "$NAME" --user "$NAME" || break
done
```

To remove them later, after every run is reconciled and exported:

```sh
for NAME in $USERS; do
  mc admin user remove "$CLUSTER" "$NAME" && mc admin policy remove "$CLUSTER" "$NAME"
done
```

Then delete the four `$CLUSTER-avf-tenant-*.json` files in `$DIR`. They hold the secrets.

## Not covered by step 1

Groups, access keys, temporary credentials, withdrawn permissions, versions, encryption, quotas, shared buckets with a prefix per tenant, Keycloak, and load from a noisy neighbour. MinIO's pages do not say how quickly a changed policy or a disabled user takes effect; step 2 measures it.

## Decisions for the owner

1. Are these four users and their policies right?
2. Do your production tenants get policies like these? If not, the tests should use the production ones, because isolation depends on the policy.
3. Who runs the setup commands?
4. Is it acceptable that a tenant sees the names of other tenants' buckets, if AIStor shows them?

## Order of work

1. The owner approves the users and policies.
2. Build and test everything against the stand-in, then an independent review and fixes.
3. The users are created, and the owner attests the changed profile.
4. All tests run on `cl1miniossl`, with the owner's approval.
