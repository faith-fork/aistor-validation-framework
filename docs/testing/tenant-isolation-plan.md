# Tenant isolation plan

**Status:** the owner approved the four users and policies on 2026-12-27. **All five tests [passed](#result) once on `cl1miniossl`** on that day, and [on `cl2miniossl`](core-s3-plan.md#result-on-the-second-cluster) on 2026-12-28, on one AIStor release. A separate Claude agent [reviewed](../reviews/phase-1b-safety-self-review.md) them; the fixes were checked only by their author. `cl2miniossl` has no such users yet. It details the first part of the [tenancy strategy](multi-tenancy.md).

## Question

Can one tenant see, change or delete another tenant's data or settings on AIStor? A tenant here is a user with a policy for its own buckets, as [MinIO describes it](https://docs.min.io/aistor/administration/multi-tenancy/). A failure [blocks a release](qualification-plan.md#release-gate).

## Two steps

| Step | What it tests | Who creates users and policies |
|---|---|---|
| **1. Fixed users** (this plan) | Isolation between two tenants, a read-only user, and a user who may not delete | Set up once by hand, with the commands below |
| **2. Users that change** ([proposed plan](tenant-credentials-plan.md)) | Groups, access keys, temporary credentials, changed or withdrawn permissions, any number of tenants | A separate tool with administrator access. What a tenant can make itself needs none |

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
- **File names:** the object rules cover only names that start with `avf-`. Because `*` also matches `/`, they cover names with `/avf-` further on as well. A tenant can still overwrite files, also the keeper, who may not delete.
- **Passwords:** MinIO [documents](https://docs.min.io/aistor/administration/iam/identity/built-in-identity/) that users can change their own password whatever their policy says. Each secret therefore stays only on the runner host, in a private file.

### Lessons for production policies

- MinIO's example gives a tenant `s3:*` on its own bucket. That includes the bucket's policy, so the tenant could open the bucket to everyone. The policies here list each action instead.
- A pattern such as `acme-*` also matches the buckets of a tenant named `acme-bank`. This follows from how such patterns work, so it is not tested. Production policies should name each bucket in full, or end tenant names with something that cannot occur in another name.

## Tests

Every test makes two buckets, one per tenant, with small files in them.

| Test | What it does | Expected |
|---|---|---|
| `IAM-TEN-002` | Tenant A lists, reads, writes, tags, copies, uploads in parts and deletes in its own bucket | All work |
| `IAM-TEN-003` | Tenant B tries the same on A's bucket; see [the attempts](#what-tenant-b-tries) | All refused, nothing changed |
| `IAM-TEN-004` | Names that could confuse the check: `../`, its percent codes as plain text in a name, a file in B's bucket below a folder named like A's bucket, and the bucket of a tenant named `ab` | Refused. `../` may also give another error, but never a file |
| `IAM-TEN-005` | The reader tries to write and delete. The keeper stores a file and tries to delete it, alone and in a multi-delete | Refused, although an `Allow` exists for the keeper |
| `IAM-TEN-009` | Tenants try to read, set and remove a bucket's policy, read and set its tags, create and delete buckets, and read server information | All refused |

### What tenant B tries

- **Read:** list files, read a file, its size, its metadata, its tags, and part of it; open it with a link that B signed; copy it, whole and in parts, into B's own bucket.
- **Change:** write a new file, overwrite, delete one and several, change and remove tags, copy a file from B into A's bucket.
- **Uploads in parts:** list A's unfinished uploads, start one, add a part to A's upload, complete it, cancel it.
- **Look around:** list all buckets. MinIO's pages do not say what a limited user sees, so the answer is recorded. Seeing the name of another tenant's bucket is reported for the owner's decision.

## What makes a result trustworthy

1. **Refused means refused.** Only HTTP 403 counts, with the error `AccessDenied` in the answer; only the answer to a HEAD request has no body. A timeout, a server fault or "not found" is not a refusal, and neither is a refusal of one of the framework's own requests around the attempt.
2. **Each attempt is known to work.** Tenant A first makes the same kind of request in its own buckets, with copies from one bucket to another. Otherwise a mistake in our request would look like protection. Where no tenant may do it at all, the report says that this check is missing.
3. **The credentials work.** Each user does what it may do before and after the attempts. Otherwise a broken credential would look like perfect isolation.
4. **Nothing changed.** `avf-runner` compares content, metadata, tags, file list and unfinished uploads before and after. After each refused attempt that would create something, it also checks that nothing appeared. A refusal with a side effect is a failure.
5. **"Not found" is not a refusal.** It would tell B whether a file of A exists. It is reported as a failure.

## If isolation is broken

An attempt that wrongly succeeds must do no harm and must not stop cleanup:

- It can only reach this run's own test buckets with test data.
- The attempt to change bucket tags sends our ownership marker unchanged plus one extra tag. The attempt to delete a bucket is made on one that holds files. The attempt to set a bucket policy only allows reading a file that does not exist.
- No attempt creates a user, a policy or an access key.
- Everything that a tenant creates is registered first, like every other write, so cleanup finds it. Only `avf-runner` cleans up.

## What was built

| Change | Why |
|---|---|
| Several named credentials in one profile | The optional field [`tenant_users`](../operations/configuration-and-environments.md#profile-for-a-real-cluster). This changes the profile, so it needs a new attestation by the owner |
| Each request records which user sent it | The report has a column "Sent as" |
| All secrets are removed from every output | Each tenant's secret must be known before anything is written |
| Before the first write, each tenant's credential is checked: it has the expected user name, works, and is refused outside `avf-` names | A wrong or much too broad credential must stop the run. Whether it reaches another tenant is what the tests find out |
| Bucket names of the form `avf-tenant-a-<run>-…` | Policies need a fixed start; the run's own mark stays in the name and is still checked before every delete |
| A new class of failure, *isolation failure*, that blocks a release comparison without a baseline and can never be a [known difference](../operations/upgrade-regression.md#known-differences) | The release gate demands it |
| The stand-in enforces policies per user | So that each test can be shown to notice a broken isolation |

Without `tenant_users` in the profile, these tests are skipped.

Local tests open each of 42 holes in the stand-in, one at a time, such as "tenant B may delete". Each is noticed by the right check, and nothing is left behind.

`reconcile` and `export` do not need the tenants' credentials.

**Confirmed on `cl1miniossl`:** AIStor answers these refusals with `AccessDenied`; see the [result](#result). If a release checks a request before the permission, and answers "not found" or "invalid", the test reports an isolation failure that has to be looked at.

## Result

The five tests ran once, on 2026-12-27 on `cl1miniossl`, as part of the [fifth combined run](core-s3-plan.md#result-of-the-fifth-combined-run), on AIStor release `2026-09-19T17:05:25Z`. **All passed**, and everything created was deleted.

| Question | What AIStor did |
|---|---|
| Can a tenant work in its own bucket? | Yes, with every kind of request tried |
| Can tenant B reach A's files or uploads? | No. Every attempt was refused with `AccessDenied`, and nothing changed |
| Can a similar name get past the boundary? | No. The bucket of tenant `ab` and the folder named like A's bucket were refused |
| Does `../` get past it? | No. A path with `../` was refused as an invalid name (HTTP 400, `XMinioInvalidResourceName`); its percent codes as text found no file (HTTP 404) |
| Does an explicit `Deny` win over an `Allow`? | Yes, for a single and a multi-delete |
| Can a tenant change bucket settings, create or delete buckets, or read server information? | No |
| Does a tenant see the names of other tenants' buckets? | Tenant B's list of buckets did not show A's bucket |

This holds for these four policies, this release and this cluster. It says nothing about [what step 1 does not cover](#not-covered-by-step-1).

## Set up the users

*Done on `cl1miniossl` on 2026-12-27, at the owner's request. The policies read back exactly like the files.* **Changes the cluster; run only after the owner's approval.** Run on the runner host, one block at a time.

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

Groups, access keys, temporary credentials, withdrawn permissions, user administration, versions, encryption, quotas, shared buckets with a prefix per tenant, Keycloak, and load from a noisy neighbour. MinIO's pages do not say how quickly a changed policy or a disabled user takes effect; step 2 measures it.

## Decisions for the owner

1. *Approved on 2026-12-27.* Are these four users and their policies right?
2. Do your production tenants get policies like these? If not, the tests should use the production ones, because isolation depends on the policy.
3. *Answered on 2026-12-27: the agent, at the owner's request.* Who runs the setup commands?
4. *No longer needed: AIStor did not show them.* Is it acceptable that a tenant sees the names of other tenants' buckets, if AIStor shows them?

## Order of work

1. *Done.* The owner approves the users and policies.
2. *Done; the fixes after the review were checked only by their author.* Build and test everything against the stand-in, then an independent review and fixes.
3. *Done on 2026-12-27.* The users are created, and the owner attests the changed profile.
4. *Done on 2026-12-27.* All tests run on `cl1miniossl`, with the owner's approval.
