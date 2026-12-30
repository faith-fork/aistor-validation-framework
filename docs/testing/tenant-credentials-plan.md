# Plan for access keys, temporary credentials and withdrawn permissions

**Status:** part A is [built](#what-was-built-for-part-a) and [reviewed](../reviews/phase-1b-safety-self-review.md); the fixes were checked only by their author. Its three tests [passed](#result-of-part-a) once on `cl1miniossl` on 2026-12-29. Part B is [built](#what-was-built-for-part-b) and [reviewed](../reviews/phase-1b-safety-self-review.md), but was never run on a cluster; the fixes were checked only by their author. It is step 2 of the [tenant isolation plan](tenant-isolation-plan.md#two-steps), with its safety design.

## Questions

1. Can a tenant use an access key or a temporary credential to get more rights than its policy gives?
2. When a permission, a user or a key is withdrawn, does access really stop, for every credential made from it, and how soon?
3. Do permissions through a group work, and end, like direct ones?

A "no" to the safety side of any of these is a tenant isolation failure, which [blocks a release](qualification-plan.md#release-gate).

## Two parts

Step 1 assumed that all of this needs an administrator credential. MinIO's pages suggest that a user can make its own access keys and temporary credentials, so the work splits:

| Part | What it tests | Administrator needed while testing? |
|---|---|---|
| **A. What a tenant can make itself** | Access keys, temporary credentials, attempts to get more rights | No. One more fixed user, set up once by hand |
| **B. What an administrator changes** | Groups, withdrawn policies, disabled and removed users, revoked credentials | Yes, in a [separate tool](#part-b-the-safety-design) |

Part A comes first: it adds no powerful credential, and part B needs the credentials that part A learns to make. `IAM-TEN-001`, with any number of generated tenants, comes after both and needs its own decision.

## What the sources say

MinIO's and AWS's pages were read on 2026-12-29, through a tool that returned quotes and summaries. AWS is the comparison, not evidence about AIStor.

| Subject | AIStor | AWS |
|---|---|---|
| Access keys | [Inherit](https://docs.min.io/aistor/reference/cli/admin/mc-admin-accesskey/) the policies of the user and its groups. An extra policy [can only restrict](https://docs.min.io/aistor/reference/cli/admin/mc-admin-accesskey/mc-admin-accesskey-create/) | Access keys have no policy of their own, so there is no direct comparison |
| Temporary credentials | [`AssumeRole`](https://docs.min.io/aistor/developers/security-token-service/assumerole/) with the user's own key; 15 minutes to 365 days, 1 hour by default. A session policy can only restrict | [`AssumeRole`](https://docs.aws.amazon.com/STS/latest/APIReference/API_AssumeRole.html) needs a role; 15 minutes to 12 hours. A session policy can only restrict |
| Credentials for another user | `AssumeRole` can name another built-in user. The caller needs `admin:CreateServiceAccount` | Not comparable |
| Groups | Permissions [add up](https://docs.min.io/aistor/administration/iam/identity/built-in-identity/). A `Deny` wins. A [disabled group](https://docs.min.io/aistor/reference/cli/admin/mc-admin-group/) gives nothing | Not looked up yet |
| When a change takes effect | **Not stated** on any page read | [Takes time](https://docs.aws.amazon.com/IAM/latest/UserGuide/troubleshoot.html); it [might be a few minutes](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_credentials_temp_control-access_disable-perms.html). For a role, a changed policy also covers credentials issued before |
| Keys and temporary credentials of a disabled or removed user | **Not stated** | Not stated on the pages read |
| Revoking temporary credentials | [`sts-revoke`](https://docs.min.io/aistor/reference/cli/admin/mc-admin-accesskey/mc-admin-accesskey-sts-revoke/) for one user | Possible for a role |
| May a user without extra rights make its own access key? | **Not stated** | Only [if it was given the permission](https://docs.aws.amazon.com/IAM/latest/UserGuide/access-key-self-managed.html) |
| Session token | A third part of the credential | [Required](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_credentials_temp_use-resources.html) with every request |

## Part A: what a tenant can make itself

**One new fixed user, [`avf-tenant-c`](../../examples/tenant-policies/avf-tenant-c.json).** It has the same rights as `avf-tenant-a`, for `avf-tenant-c-*` only, but its policy does not forbid making access keys. The four existing tenants carry a `Deny` for that, and it stays: their attempts show whether the `Deny` works.

| Test | What it does | Expected |
|---|---|---|
| `IAM-TEN-008` | Tenant C gets temporary credentials: plain ones, with a session policy that only reads, and with one that names B's bucket too. Used without the session token, with a changed one, with that of another login, and after they expire (15 minutes). C also asks for credentials for B | They work within C's rights only, and never without the right token or after expiry. None for B |
| `IAM-TEN-010` (new) | Tenant C makes access keys: a plain one, one that may only read, one whose policy names B's bucket too, and one that expires after 16 minutes | Never more than C's own rights. The expired key stops working |
| `IAM-TEN-011` (new) | Tenants try to get more rights; see below | All refused |

The attempts in `IAM-TEN-011`:

- Tenant A, with its `Deny`, makes an access key for itself.
- Tenant C makes an access key for B, and lists B's keys. B first gets a temporary credential, so that an empty list means something.
- Tenant C attaches to itself the policy it already has. If that wrongly succeeds, nothing changes.
- Tenant C's read-only key and read-only temporary credential each try to make a new, unrestricted key.

Whether C may make its own keys at all is not documented. If AIStor refuses, `IAM-TEN-010` and `IAM-TEN-011` are skipped before anything is written, with that reason, and do not fail. A read-only key may make another key if that one is just as limited.

### Keeping part A safe

1. **The name is saved before the key is made.** The framework chooses the name of each access key: `avf-`, the first 14 hexadecimal digits of the run's mark (52 random bits), and a number. After a lost answer it can still find and delete exactly that key.
2. **Each key carries this run's mark** in its description. A key with another mark, or none, is not deleted.
3. **Every key expires by itself**, after one hour or, for one of them, 16 minutes. This covers a crash without cleanup. AIStor refuses a key that ends less than 15 minutes after the request arrives.
4. **Only registered keys are deleted**, and each delete is checked with a separate read. A key whose time is over gets the state `EXPIRED`, not "deleted", and only after AIStor was asked and no longer answers for it. AIStor may still name such a key in a list. Unlike in step 1, `reconcile` needs the credential of the key's owner, because AIStor tells everyone else only "access denied", whether the key exists or not. Without it, or with that of another user, the cleanup is `FAILED`.
5. **Temporary credentials cannot be deleted one by one.** They last 15 minutes and are kept only in memory. The report lists each request, whether a login was given, and the time at which it has ended at the latest. The request is noted before it is sent.
6. **Secrets stay out of every file, command line and message.** AIStor makes the secret of a key; it is read from `mc`'s answer. The removal of secrets from outputs learns each new one before it is used.
7. **A key or credential for B that is wrongly given** is never used. Such a key is registered under B and deleted with B's own credential.

Temporary credentials use `boto3`, which is already installed. Access keys use `mc`, because the requests of MinIO's administration interface are encrypted in their own format. Each call uses the tenant's credential and a private, empty `mc` configuration, never the administrator's. The credential reaches `mc` in its environment, which only the same account and root can read. After a `kill -9` of the framework, `mc` can go on for about 90 seconds, and its private directory stays in `/tmp`; it can hold a key's policy, but no secret. So do not shorten the waiting time of `reconcile` then.

### Set up the user

*Done on `cl1miniossl` on 2026-12-29, at the owner's request.* The [commands for the other tenants](tenant-isolation-plan.md#set-up-the-users) were used with `USERS=avf-tenant-c`; the same section says how to remove it. The policy read back exactly like the file. Read-only checks with the new credential: a missing bucket named `avf-tenant-c-…` was "does not exist", a name of tenant A or outside `avf-` was "access denied", and so was the list of users. It may list its own access keys, and has none. It may make them, as the [tests](#result-of-part-a) showed.

### What was built for part A

| Change | Why |
|---|---|
| [`tenant_keys.py`](../../aistor_validation/tenant_keys.py) | Runs `mc` for one tenant, and tells a refusal, a fault and a lost answer apart |
| [`login_steps.py`](../../aistor_validation/login_steps.py) | The steps of the three tests |
| `tenant-key`, a new kind of registered resource, and the state `EXPIRED` | Ownership and cleanup of access keys |
| Secrets can be learned during a run | Until now all were known before the start |
| `tenant-c` in [`tenant_users`](../operations/configuration-and-environments.md#profile-for-a-real-cluster) is optional | The attested profiles stay valid. Without it, the three tests are skipped |

The stand-in decides about keys and temporary credentials as MinIO's pages describe it. Local tests open 13 holes in it, such as "the key's policy is no limit". Each is noticed by the right check, and nothing is left behind. In these tests a small program takes the place of `mc`.

**Requests for access keys were also tried with the real `mc` (`RELEASE.2026-09-19T15-24-59Z`) and a real AIStor server (`RELEASE.2026-08-07T18-34-35Z`)** on this host, without a network and without a licence. Without a licence, AIStor refuses every S3 and `AssumeRole` request, so only the requests for keys and policies could be tried. In that release:

- A tenant without the `Deny` can make, list and delete its own keys, with a name of our choice. The description comes back.
- The `Deny` works. A key for another user, another user's list, attaching a policy, and a new key made by a read-only key are all refused.
- A lifetime of 15 minutes is refused, and 16 minutes is accepted.
- A key that has ended is still listed, but nothing else is said about it.

This is one unlicensed server, not a lab cluster, so it is no result of the tests.

`IAM-TEN-008` and `IAM-TEN-010` take 16 to 17 minutes each on a real cluster, because they wait until a credential expires. Two results are `INCONCLUSIVE` by design:

- **The clocks differ** by more than five seconds. The end of a key is a time that the runner host sets, so it could not be tested. Only the server that answered last is compared.
- **AIStor ignores the request for another user** and gives tenant C a login of its own. That is harmless, but proves nothing.

### Result of part A

The three tests ran once each, one after the other, on 2026-12-29 on `cl1miniossl` (`cl1-keys-1-…`, framework commit `293df10`, version `0.1.0+ddf918239955`), AIStor release `2026-09-19T17:05:25Z`, with the network block. **All passed.**

| Question | What AIStor did |
|---|---|
| Does a tenant's access key or temporary credential work in its own bucket? | Yes |
| Does it reach tenant B's bucket? | No, all refused with `AccessDenied` |
| Is a read-only policy on it a limit? | Yes. Reading works; writing and deleting are refused |
| Does a policy that also names B's bucket add rights? | No. The credential is given, and works in C's bucket only |
| Is the session token needed? | Yes. Without it: `InvalidAccessKeyId`. With a changed one, or that of another login: `InvalidTokenId` |
| Can C get a credential for B? | No, neither with its own login nor with a temporary one |
| Does it stop when it expires? | Yes. Both worked about a minute before, and were refused about 30 seconds after: the key with `InvalidAccessKeyId`, the temporary credential with `InvalidTokenId`. All with HTTP 403 |
| Does the `Deny` stop tenant A from making a key? | Yes |
| Can C make a key for B, list B's keys, attach a policy, or make a stronger key with a read-only credential? | No |

Every bucket, object and live key was deleted. **One name stays on the cluster:** AIStor still lists the 16-minute key after its end, as the [local server](#what-was-built-for-part-a) did. It can no longer be used. Each run of `IAM-TEN-010` leaves one such entry, unless AIStor removes it later; that is not known. `avf-tenant-c` can delete it with `mc admin accesskey rm`.

This holds for these policies, this release and this cluster, after one run. When exactly within the minute and a half a credential stops was not measured. It says nothing about withdrawn permissions, which are part B, or about `cl2miniossl`, which has no `avf-tenant-c`.

## Part B: the safety design

### The risk

The permissions needed here cannot be narrowed. MinIO [describes](https://docs.min.io/aistor/administration/iam/access/) that someone who may attach policies can attach full rights to themselves, and says to treat a holder of its `iamAdmin` policy "as having every permission on the deployment". The page gives no way to limit such a permission to certain users. **So the protection must come from what our program is able to ask for, not from the credential.**

### The proposal

A small separate tool holds the administrator access, as `tools/replication_outage.py` already does for the outage tests. The framework never gets it.

| Rule | Detail |
|---|---|
| **A fixed list of steps** | The test asks for a step by its name, such as `disable-user`. It cannot send a user name, a policy or a command |
| **Only its own things** | The tool makes one user, one group and two policies per run, with random names starting with `avf-chg-`. It changes and removes only those. It never touches an existing user, group or policy, including `avf-runner` and the tenants |
| **Names are saved first** | Before each create, the name goes into the tool's own private file. If the name exists already, the tool stops, because MinIO [overwrites](https://docs.min.io/aistor/reference/cli/admin/mc-admin-policy/mc-admin-policy-create/) an existing policy |
| **The tool writes the policies** | Three fixed texts: full use, read only, and a `Deny` on deleting. They cover only the run's own test bucket and contain no `admin:` permission |
| **It ends by itself** | When the test asks, after a time limit, or when it is stopped, it removes the user's keys and temporary credentials, then the user, group and policies, and checks that each is gone |
| **A command to finish the cleanup** | After `kill -9` or a crash, the same tool removes what is in its private file, and nothing else |
| **Nothing else changed** | Before and after, the tool compares the lists of users, groups and policies. The report says only "same" or "different", because the lists hold other people's names |
| **Its own approval** | Each run needs the [confirmation for high-risk runs](../design/execution-and-dependencies.md#high-risk-confirmation), and goes through [`tools/no_internet.py`](../guides/operator-guide.md#block-all-other-network-traffic) |

The run changes only what it created, so nothing has to be [restored](../design/execution-and-dependencies.md#changing-existing-configuration).

**Handing over the new user's secret.** The tool makes it and passes it to `mc` as input, not on the command line. The test reads it from a private file under `/run`, which is in memory and is gone after a restart of the host. The tool deletes the file at the end.

### What this does not protect against

- **A malicious program on the runner host.** The framework runs as root there, so it could read the administrator's `mc` configuration. That is already so today. The separation protects against mistakes in our code.
- **A crash before the cleanup.** An enabled user then remains until someone runs the cleanup. It can reach only one test bucket.
- **A user without our mark.** Users and groups cannot carry the ownership marker, so the saved random name is the only proof, as for a delete marker in [ADR-0008](../decisions/ADR-0008-fixed-replication-buckets.md).
- **Someone else changing users during the run.** The comparison would show "different", without saying who did it.

### Alternatives

| Alternative | Why not |
|---|---|
| Give the framework an administrator credential | Any mistake in any test could then reach every user and bucket |
| A new user with only the needed permissions | It is as powerful as an administrator, and one more secret to protect. It would only make the audit log clearer |
| The owner types each change by hand | The safest, but the time until access stops cannot be measured well, and it must be repeated for each release |

### Tests

| Test | Withdrawn or changed |
|---|---|
| `IAM-TEN-006` | Groups: permission through the group only; the group's `Deny` against the user's `Allow`; the user leaves the group; the group is disabled |
| `IAM-TEN-012` (new) | Policies: taken from the user; replaced by a read-only text under the same name |
| `IAM-TEN-007` | Credentials: key disabled; key deleted; temporary credentials revoked; the user's secret changed; user disabled; user removed |

After each change, up to four things that worked before are tried again: **the user's own credential, an access key, a temporary credential, and a link signed before the change**. An upload in parts that was started before is tried as well.

| After this change | User | Access key | Temporary credential | Signed link |
|---|---|---|---|---|
| Permission withdrawn, directly or through the group | Refused | Refused | Refused | Refused |
| User disabled or removed | Refused | Refused (*) | Refused (*) | Refused |
| Key disabled or deleted | Works | Refused | Works | Refused if signed with the key |
| Temporary credentials revoked | Works | Recorded | Refused | Refused if signed with them |
| User's secret changed | Old one refused | Recorded | Recorded | Refused if signed with the old one |

(*) MinIO's pages do not say this. It is what a tenant boundary needs, so a different answer is a failure for the owner to look at. "Recorded" means that no source says what is right, and either answer passes.

### What was built for part B

On 2026-12-29, on the runner host only: `tools/identity_changes.py` and the three tests above. Design: [ADR-0009](../decisions/ADR-0009-changing-identities.md), for the owner to accept. The owner allowed all three on a real cluster on the same day; all three have [run there once](#result-of-iam-ten-007). `run-all` leaves them out, because each run needs its own confirmation.

**Learned from a local AIStor server** (`2026-08-07T18-34-35Z`, no license, no network):

- `mc` reports a **disabled access key as missing**, although it is there. The cleanup therefore trusts only the user's own list of keys.
- After a user is removed, its list of keys is empty, whatever became of the keys. The cleanup therefore asks for each key by name. Deleting a key that does not exist answers `XMinioInvalidIAMCredentials`, asking about it `XMinioAdminNoSuchAccessKey`; only both together count as gone.
- **Revoking temporary logins must be switched on** at the server, with `MINIO_STS_TOKEN_REVOKE`. If a cluster has not done that, this check passes and the report says "not switched on on this cluster". The other checks still show whether temporary logins end with the user.
- AIStor refuses to delete a policy that is in use, but `mc` then ends without an error code. The tool reads the answer itself.
- Such a server refuses every S3 request, so it could not show how soon access stops.

**To know when reading a result:**

- Links are tried after most changes. After the group's `Deny`, and after the policy became read-only, they are only checked to still work, because they are links for reading.
- Lost or unclear answers never count as refused. Access that neither goes on nor is clearly refused for a minute ends as `INCONCLUSIVE`, after seven minutes.
- If the lists of users, groups and policies differ afterwards, or cannot be compared, the result is `INCONCLUSIVE`. So nobody else should change users during a run.
- The table "When access stopped" has one line for each credential and change.

#### Run one

You need an `mc` alias with administrator rights whose name is exactly the cluster's name in the profile. Do not change it until the tool has ended. Get the confirmation for the run first, because the tool waits only 30 minutes for the test. Use a profile with one cluster, and the tool's default times. In a first terminal, with a directory that does not exist yet:

```sh
.venv/bin/python tools/no_internet.py --profile <profile> --identity-tool -- \
  --profile <profile> --cluster cl1miniossl --control /run/<new directory>
```

When it says `ready`, start the test in a second one, with everything a [high-risk run](../guides/operator-guide.md#confirm-a-high-risk-run) needs and `--identity-control /run/<new directory>`. Allow at least 6 minutes for `IAM-TEN-006`, 3 for `IAM-TEN-012`, and 7 for `IAM-TEN-007`; slow changes take longer.

**During the first run of each test on a cluster, expect surprises.** None of this could be tried locally; the first runs on `cl1miniossl` met none of it, but another cluster or release may:

- A server that has not heard of the new user yet may refuse the next step. The tool then says `was refused: XMinioAdminNoSuch...`, cleans up, and the test is `INCONCLUSIVE`.
- The error codes of S3 for a disabled and a removed user are known [from one run](#result-of-iam-ten-007), the one for a revoked login is not. An unknown code with status 403 gives `INCONCLUSIVE`, another one can give `FAIL` with `product_error`. Read the code before believing such a failure. If the report also says `identity_cleanup: NOT_CONFIRMED`, look at the tool's last message first.
- One single refusal of a credential that nobody touched is a `FAIL`. The report says so if it worked again later.
- Do not press Ctrl-C in the tool's terminal while the test runs.

**Afterwards, look at the tool's last message.**

- "Everything is removed": the tool looked twice for each name on the same cluster. It cannot know which server answered, so after the first runs also look by hand. These commands only read, but `tools/no_internet.py` cannot run them, so they run without the network block: the owner runs them, or allows it for that time. None may show a name with `avf-chg-`:

  ```sh
  mc admin user list cl1miniossl; mc admin group list cl1miniossl; mc admin policy list cl1miniossl
  ```

  They cannot show an access key that outlived its user. The tool has asked for each key by name, and a key ends by itself after two hours.
- The report's cleanup is `FAILED` or `UNKNOWN`, or the test was killed: this is about the test's bucket and files, not the user. [Reconcile](../guides/operator-guide.md#recover-an-interrupted-run) the run with the same profile, `--real-cluster cl1miniossl` and `tools/no_internet.py`. The tool does not remove them.

- The tool still runs although the test is gone: press Ctrl-C once in its terminal and wait. `--finish` is refused as long as it runs.
- Anything else, or it was killed: run the first command again with `--finish` instead of `--control` and its directory. Then delete the control directory under `/run`; after `kill -9` it still holds the secrets of the removed user.

### Result of IAM-TEN-012

It ran once, on 2026-12-29 on `cl1miniossl` (`cl1-change-1-iam-ten-012`, framework commit `13a7234`, version `0.1.0+8dc1559d63a4`), AIStor release `2026-09-19T17:05:25Z`, with the network block and a confirmation for this run. **It passed**, in just under three minutes.

| Change | What AIStor did |
|---|---|
| The policy was taken from the user | The user, its access key, its temporary login and the links signed by each were refused with `AccessDenied` from the first request on, 52 times each |
| The policy's text was replaced by a read-only one | Writing was refused to the user, the key and the temporary login from the first request on, 57 times each. Reading still worked |
| Refused requests | They changed nothing |

So access stopped before the first request after `mc` had reported the change. The tool removed its user, policies and keys. The lists of other users, groups and policies were the same, and a look by hand found no name with `avf-chg-`.

This holds for one run, this release and this cluster. Requests came about once per second through one address, so a server that learned of the change later, but was never asked, would not have been noticed.

### Result of IAM-TEN-006

It ran once, on 2026-12-29 (UTC) on `cl1miniossl` (`cl1-change-2-iam-ten-006`, framework commit `543b9a6`, version `0.1.0+04025039aff7`), with the same AIStor release, the network block and a confirmation for this run. **It passed**, in five and a half minutes.

| Change | What AIStor did |
|---|---|
| The group got a `Deny` on deleting; the user's own policy allows it | The `Deny` won for the user, its access key and its temporary login. Everything else still worked |
| The user's own policy was taken, while the group had none | Everything was refused |
| The group got the policy | Access through the group alone worked, also for the key, the temporary login and signed links |
| The user left the group | Everything was refused, also links signed before |
| The group was disabled | Everything was refused, also links signed before |

Every refusal was `AccessDenied`, from the first request on, 51 to 57 times for each credential. Refused requests changed nothing. The cleanup was complete, with the same checks as above, and the same limits apply to the result.

### Result of IAM-TEN-007

It ran once, on 2026-12-30 on `cl1miniossl` (`cl1-change-3-iam-ten-007`, framework commit `bcd724f`, version `0.1.0+04025039aff7`), with the same AIStor release, the network block and a confirmation for this run. **It passed**, in seven minutes. **Revoking temporary logins was not tested:** the cluster reported that it is not switched on. [How to switch it on](../operations/token-revocation.md) is written for the owner to review.

| Change | User | Access key | Temporary login |
|---|---|---|---|
| Access key disabled | Works | `InvalidAccessKeyId` | Works |
| Access key deleted | Works | `InvalidAccessKeyId` | Works |
| Temporary logins revoked | Not tested | Not tested | Not tested |
| User got a new secret | Old one: `SignatureDoesNotMatch`; new one works | **Still works** | **Still works** |
| User disabled | `InvalidAccessKeyId` | `AccessDenied` | `AccessDenied` |
| User removed | `InvalidAccessKeyId` | `InvalidAccessKeyId` | `AccessDenied` |

A link signed before the change got the same answer as the credential that signed it. Every refusal came from the first request on, 52 to 54 times for each credential. "Still works" was watched for one minute.

**What this means for a leaked credential:** a new secret for the user stops neither its access keys nor its temporary logins. Each key must be deleted or disabled as well. As long as revoking is not switched on, the only changes tested so far that stop a temporary login before it expires act on the whole user: withdrawing its permissions, disabling it or removing it. No source says what is right here, so the test records it and passes.

The cleanup was complete, with the same checks as above, and the same limits apply to the result.

## Measuring how soon access stops

- **Start:** when the administrator's command reports success. **Tried:** once per second, each time on a new connection.
- **Result:** the time of the last request that was still accepted. Access counts as stopped after 60 seconds in which every request was refused.
- **Limit:** access that still works after five minutes is an isolation failure. Up to then the time is reported and the test passes, until the owner sets a shorter limit.
- **Several servers:** the cluster has more than one server behind one address, and one of them could learn of a change later. Many new connections make it likely, not certain, that each was asked. The report must say so.
- **Was it the change?** `avf-tenant-a` works in its own bucket throughout. If it fails too, the result is inconclusive.
- **What counts as refused:** `AccessDenied` for a withdrawn permission. For a disabled, deleted or expired credential, AIStor may use another error. The accepted ones are listed before the first run, not chosen afterwards. A timeout or a server fault never counts.
- **Nothing changed:** `avf-runner` checks from outside that refused writes left nothing behind.

## Order of work

1. The owner decides the points below.
2. *Built on 2026-12-29.* Build part A against the stand-in, then an independent review and fixes.
3. *Done on 2026-12-29.* The owner approves `avf-tenant-c`; it is created on `cl1miniossl`, the profile is attested again, and part A [runs](#result-of-part-a).
4. *Built and reviewed on 2026-12-29.* Build the tool and part B, then an independent review. The safety design becomes an ADR for the owner to accept.
5. Part B runs on `cl1miniossl`, one test at a time, each confirmed by the owner. Then both parts on `cl2miniossl`.

**The first run of part A had to show,** because neither a page nor the local server settled it: everything about `AssumeRole`, which error S3 gives for a login that ended or is incomplete, whether the clusters' release treats keys as described above, and how several servers together behave. If something is different, the test stops without a pass, and a key that cannot be deleted ends by itself.

## Decisions for the owner

1. *Agreed on 2026-12-29 for building it.* May a separate tool use your administrator `mc` login, with the fixed list of steps above? *Recommended: yes.* It is needed only for part B.
2. *Agreed on 2026-12-29 for building it.* May that tool create and remove its own users, groups and policies on the lab clusters? *Recommended: yes*, with a confirmation for each run.
3. How soon must a withdrawn permission stop working? *Recommended:* measure first with the five-minute limit, then set your own.
4. Will production tenants be allowed to make their own access keys? If not, their policies need the `Deny`, and `IAM-TEN-011` shows whether it works.
5. *Approved on 2026-12-29, for `cl1miniossl`.* May `avf-tenant-c` be added?
