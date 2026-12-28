# Bucket replication plan

**Status:** the owner answered the [questions](#decisions-for-the-owner) on 2026-12-27. Step 0 is built and [passed](core-s3-plan.md#result-of-the-sixth-combined-run) once on `cl1miniossl`. A separate Claude agent [reviewed](../reviews/phase-1b-safety-self-review.md) it; the fixes were checked only by their author. Step 1 is [built](#what-step-1-covers-so-far); its four tests [passed](#result-of-step-1) once on the real clusters. A separate Claude agent [reviewed](../reviews/phase-1b-safety-self-review.md) it three times; the fixes were checked only by their author. The buckets, users and the rule [are set up](../operations/replication-setup.md) since 2026-12-28. Each contact with one still needs the owner's go-ahead. It details the bucket part of the [replication strategy](replication.md). AIStor and AWS pages were read on 2026-12-27.

## Question

If a file is written, changed or deleted on `cl1miniossl`, does `cl2miniossl` end up with exactly the same, and how long does it take? Later: does this also work in both directions at once? Wrong or lost data [blocks a release](qualification-plan.md#release-gate).

The [stage order](qualification-plan.md#stage-order) puts replication after encryption and Keycloak. This plan covers unencrypted buckets with built-in users first. The tests are repeated once encryption is on.

## Three steps

| Step | What it tests | Rules |
|---|---|---|
| **0. Versions on one cluster** | `S3-VSN-001`, `S3-VSN-002`, `S3-VSN-003`: keep, read and delete versions | None. AIStor [requires versioning](https://docs.min.io/aistor/administration/replication/bucket-replication/bucket-replication-requirements/) on both buckets |
| **1. One way** | `cl1miniossl` to `cl2miniossl` | One fixed rule, set up once by hand |
| **2. Both ways** (later; production is one-way) | The same file changed on both clusters | Two fixed rules on another pair of buckets, set up by hand |

Later, each with its own plan: files that existed before the rule (`REPL-BKT-002`), filters (`REPL-BKT-004`), Object Lock (`REPL-BKT-007`), changing rules (`REPL-BKT-008`).

### Why the rules are set up by hand

Creating a rule also stores the address and password of the other cluster, and needs [`admin:SetBucketTarget`](https://docs.min.io/aistor/reference/cli/mc-replicate/mc-replicate-add/). AIStor's pages do not say whether that permission can be limited to some buckets, nor whether removing a rule also removes the stored password. A framework with that permission might redirect other buckets. So the buckets and rules stay in place between runs, and each run adds and removes only its own files.

## What must be set up

| Where | What | Who may use it |
|---|---|---|
| Both clusters | Bucket `avf-repl-oneway`, with versioning and the tag `avf-fixed-bucket=replication`. An administrator sets both, because `avf-runner` may not. Step 2 adds `avf-repl-twoway` | Only these tests |
| `cl2miniossl` | User [`avf-replica`](../../examples/replication-policies/avf-replica.json), used by `cl1miniossl` to deliver the copies. It reaches only `avf-repl-*` buckets. Step 2 needs one on `cl1miniossl` too | Only the other cluster |
| `cl2miniossl` | User `avf-runner`, with its own secret ([how](../operations/runner-credential.md)) | The framework |
| Both clusters | More permissions for `avf-runner`, on `avf-*` buckets only: see, read and delete versions, switch versioning on, read the replication rule. A `Deny` keeps it from creating, deleting or re-tagging `avf-repl-*` buckets and from changing their versioning. [The example policy](../../examples/runner-policy.json) has all this. Both clusters have it since 2026-12-28; it had to be there before those buckets exist | The framework |
| `cl1miniossl` | The rule, for all files, including delete markers and permanent deletes | – |

The policy for `avf-replica` follows [AIStor's example](https://docs.min.io/aistor/administration/replication/bucket-replication/bucket-replication-requirements/), limited to our buckets and without the actions that set Object Lock, retention and legal hold. Whether AIStor accepts it without those is to be confirmed.

[The exact commands](../operations/replication-setup.md) are written; all seven have been done. The rule must be created with a stored `mc` alias, not with the password in the command, where other users of the host could see it.

**Before any of this:** `cl2miniossl` needs its own attestation, a passing `S3-BKT-PROBE-002`, and preferably one full run of the existing tests. Otherwise a fault of the cluster looks like a fault of replication. Both clusters must run the same AIStor release, as AIStor requires.

## Tests

| Test | What it does | Expected |
|---|---|---|
| `REPL-BKT-001` | Write on `cl1miniossl`: small, empty and larger files, metadata, tags | Same content, metadata and tags on `cl2miniossl` |
| `REPL-BKT-003` | Overwrite a file, change its tags, delete it, and permanently delete one version | Same versions in the same order. Both kinds of delete are copied |
| `REPL-BKT-010` | Upload one file in parts on `cl1miniossl`, with metadata and tags | Same content, metadata and tags on `cl2miniossl` |
| `REPL-BKT-009` | Write one file directly on `cl2miniossl` | It does not appear on `cl1miniossl`, because the rule is one-way |
| `REPL-BKT-005` (step 2) | Write different files on both sides, then the same file on both at nearly the same time | Different files: both sides have both. Same file: both sides end up **equal**. Which one wins is recorded, because the AIStor pages read for this plan do not say |
| `REPL-BKT-005` (step 2) | Wait after everything has arrived, and count versions again | No new versions, so copies do not circle between the clusters |

Every test records the time until each file arrived, apart from pass or fail. AIStor documents no figure.

### Known in advance: AIStor and AWS differ

| Behavior | AIStor | AWS |
|---|---|---|
| Permanently deleting one version | Copied, [unless the rule leaves it out](https://docs.min.io/aistor/reference/cli/mc-replicate/mc-replicate-add/) | [Never copied](https://docs.aws.amazon.com/AmazonS3/latest/userguide/replication-what-is-isnot-replicated.html), as protection against malicious deletes |
| Delete markers | Copied, unless the rule leaves it out | [Not copied by default](https://docs.aws.amazon.com/AmazonS3/latest/userguide/replication-what-is-isnot-replicated.html) if the rule has a filter |
| Files encrypted with the client's own key (SSE-C) | [Not supported](https://docs.min.io/aistor/administration/replication/bucket-replication/bucket-replication-requirements/) | Copied |
| Files that existed before the rule | AIStor's pages contradict each other: [by default yes](https://docs.min.io/aistor/administration/replication/bucket-replication/), [by default no](https://docs.min.io/aistor/reference/cli/mc-replicate/mc-replicate-update/) | Only with Batch Replication |

## What makes a result trustworthy

1. **The copy is really on the other cluster.** AIStor can pass requests on to the other cluster ("proxying"); its pages mention this only for two-way rules and do not say which requests. A read on `cl2miniossl` could then be answered by `cl1miniossl`. So a copy counts only if `cl2miniossl` also lists the version and marks it `REPLICA`, which every test checks, and two-way rules are created with proxying off. In step 1, `cl2miniossl` has no rule and so no place to pass requests to; cleanup therefore relies on its list alone.
2. **"Not copied" needs a control.** A file that must not appear is written before one that must. Only after the second has arrived, plus a further wait, does the absence of the first count.
3. **Late is not lost.** Each file gets up to five minutes, counted from its own write. A late copy is still compared. If a copy is missing, checks that compare copies are left out, not passed.

   | After the limit | Result |
   |---|---|
   | Content differs, or the source says `COMPLETED` but the copy is missing | Data failure; blocks a release |
   | The source still says `PENDING` or `FAILED` | Failed check: not copied in time |
   | One cluster did not answer | Unknown |

4. **Watching changes the outcome.** AIStor [retries failed copies](https://docs.min.io/aistor/administration/replication/bucket-replication/) when someone reads or lists the file. The tests therefore look at the target first and read the source status only at the end. The report says so.
5. **The rule is the approved one.** Before writing, the framework reads versioning and the rule on both sides and stops if anything differs from the profile.

## Safety

- **Deletes travel.** Deleting a version on `cl1miniossl` also deletes it on `cl2miniossl`. Only versions that this run registered, and that carry its marker, may be deleted.
- **Cleanup waits for the copies.** Otherwise a late copy could arrive after cleanup. The framework waits until every file is `COMPLETED`, deletes on the source, checks both, deletes leftovers on the target only if the source is empty, with its own user, and checks both again. If a copy stays `PENDING` or `FAILED`, it can still arrive, because AIStor tries again: the result is `UNKNOWN`, and the run's files name what is left. A deleted version has no status left to read, so only the lists of both clusters show that its delete was copied.
- **The fixed buckets are never deleted by a run.** They carry a tag of their own instead of a run's marker. They must be empty of other runs' files at the start; otherwise the run stops. So one unresolved cleanup stops all later runs: the operator then reconciles that run, or deletes all versions of exactly the names in its registry, before the next one.
- **Two clusters in one profile.** Each has its own attestation, deployment ID, credential and probe run. A mix-up stops the run before the first write.
- **Confirmation for each run.** Cross-cluster tests are [high-risk](../architecture/security-and-safety.md), so each needs the 60-minute confirmation.
- **Network.** [`no_internet.py`](../guides/operator-guide.md#block-all-other-network-traffic) already allows every cluster in the profile and nothing else. **It does not cover the copies**, which the clusters send to each other. The setup must therefore show that `cl1miniossl` reaches `cl2miniossl` under a private address. Only test data travels.

## What must be built

| Part | Size of the change |
|---|---|
| Versions: register, read, list and delete each one | *Done for buckets that a run creates.* For fixed buckets see below |
| A profile and an engine run with two clusters | *Done, reviewed; fixes checked only by their author* |
| Fixed buckets that a run uses but does not own | *Done, reviewed; fixes checked only by their author*; the owner accepted the rule in [ADR-0008](../decisions/ADR-0008-fixed-replication-buckets.md) |
| Waiting with a limit, and measured times | *Done, reviewed; fixes checked only by their author* |
| A stand-in with two clusters that copies late, wrongly, twice or never | *Done, reviewed; fixes checked only by their author* |
| [Confirmation for each high-risk run](../design/execution-and-dependencies.md#high-risk-confirmation) | *Done, reviewed; fixes checked only by their author.* These tests still may not run on a real cluster: that needs the owner's approval |
| Uploads in parts into a fixed bucket | *Done, reviewed; fixes checked only by their author*; its ownership rule is point 8 of [ADR-0008](../decisions/ADR-0008-fixed-replication-buckets.md) |

## What step 1 covers so far

`REPL-BKT-001`, `REPL-BKT-003`, `REPL-BKT-009` and `REPL-BKT-010` are built. Differences from the plan above:

- Uploads in parts have their own test, `REPL-BKT-010`, so that a fault there does not hide the others. It uses two parts of about 5 MiB together, and does not compare the ETag or the number of parts of the copy. The profile must allow it: set `max_object_size_bytes` to at least 6291456 (6 MiB).
- S3 has no setting for copying permanent deletes. AIStor returns its own, `DeleteReplication`, which the tests read and require to be on. They also refuse a rule whose `Role` is not empty, because it could name another target.
- The first cluster may go on listing a permanently deleted version until its delete was copied. The tests and the cleanup wait for that, up to five more minutes; `REPL-BKT-003` has a check of its own for it.
- Times are upper bounds. They start just before the write and end when the framework first sees the copy. It asks less and less often, with pauses of at most ten seconds.
- A copy or change may be seen up to one second after the limit, because the last look needs time for its answer.
- One failed request during these long waits ends the test without a verdict, or the cleanup as `FAILED`. Both are safe: reconcile finishes the cleanup.
- AWS gives no time for a copy, and never copies a permanent delete. Those checks cite no AWS page, so none of these tests is compared with AWS as a whole.

The profile has both clusters, the source first, and names what was approved:

```json
"replication": {
  "source": "cl1miniossl", "destination": "cl2miniossl",
  "bucket": "avf-repl-oneway", "rule_destination": "<ARN shown by get-bucket-replication after the setup>"
}
```

A real command must name both: `--real-cluster` and `--real-peer`, with `--probe-run`, `--peer-probe-run` and [`--confirmation`](../guides/operator-guide.md#confirm-a-high-risk-run). `run-all` does not include these tests.

## Result of step 1

The four tests ran once each on 2026-12-28, from `cl1miniossl` to `cl2miniossl`, both with AIStor `2026-09-19T17:05:25Z`, with framework commit `7461927` (version `0.1.0+650393328892`), inside the network block and each with the owner's confirmation. **All four passed, and every cleanup is `SUCCEEDED`.**

| Test | Run | Checks passed | Manifest SHA-256 |
|---|---|---|---|
| `REPL-BKT-001` | `copy-1-repl-bkt-001` | 7 of 7 | `25022aacc204c7bf47af3796bcdc701fb0fca999ecebf4a397a279ad2636c3e4` |
| `REPL-BKT-009` | `copy-1-repl-bkt-009` | 5 of 5 | `52fcad724ae2597af2cedc1a814ea53c17f0aa7b4b00d45786edfb9ce2ae8ff3` |
| `REPL-BKT-010` | `copy-1-repl-bkt-010` | 7 of 7 | `3b6ecad7779e2cd17208af751f1ae2bd4768033f8c5c883245ae4868b0e06f00` |
| `REPL-BKT-003` | `copy-1-repl-bkt-003` | 12 of 12 | `98195566835f320158e8298439c74dc8a9f5937bcc54284a0276c438c59fc755` |

- Copies arrived with the same version IDs, content, metadata and tags, and were marked `REPLICA`. This includes a file of about 5 MiB uploaded in two parts.
- Versions, changed tags, a permanent delete and a delete marker all reached the second cluster. The delete marker has the same ID there. AWS would not have copied the permanent delete.
- The source no longer listed the permanently deleted version when it was asked about 0.05 seconds after its answer. That does not rule out a delay when the link is slow or broken.
- A file written on `cl2miniossl` had not appeared on `cl1miniossl` ten seconds after the control file was copied.
- Each copy or change was first seen within 0.8 seconds. These are upper bounds for a few small files on idle clusters, not performance figures.
- AWS gives no time for a copy, so the tests as a whole are not compared with AWS (`UNKNOWN`).

Not tested: a broken link or a stopped cluster, many or large files, and two-way rules.

## Outage tests

**Status:** `REPL-BKT-006` and `REPL-BKT-011` were built on 2026-12-28, tried only locally, [reviewed](../reviews/phase-1b-safety-self-review.md) by a separate agent, and fixed. The owner then allowed one run of each on the real clusters: [both passed](#result-of-the-outage-tests), but not without help.

| Test | During the outage | Afterwards on `cl2miniossl` |
|---|---|---|
| `REPL-BKT-006` | Overwrite a file that was copied before, and write two new ones | All arrive, unchanged and in the right order |
| `REPL-BKT-011` | Permanently delete a version, delete a file normally, change tags, write a new file | All of it is followed |

**How the outage is made.** [`tools/replication_outage.py`](../../tools/replication_outage.py) disables the user `avf-replica` on `cl2miniossl` when the test asks for it, and enables it again afterwards. Only our own rule uses that login, so no other traffic is affected, and the network stays as it is. The framework gets no administrator permission: the tool is a separate program that uses the administrator's `mc` alias, and the two talk through empty files in one private directory. The interruption also ends after three minutes, or when the tool is stopped or its terminal closes. Only `kill -9`, `kill -STOP` or a crash of the host can leave the user disabled without a message. If the request to disable gets no clear answer, the tool watches the user for three more minutes and then asks you to check it again later. In all these cases, look with `mc admin user info cl2miniossl avf-replica`; then run `mc admin user enable cl2miniossl avf-replica`.

**What it does not show.** `cl1miniossl` is refused, but still reaches `cl2miniossl`. A broken network, a stopped cluster and an outage of hours may behave differently.

**What AIStor documents** ([page](https://docs.min.io/aistor/administration/replication/bucket-replication/), read on 2026-12-28). A failed copy is tried up to three times. After that, the scanner can pick it up again at some later time, and so does any request that lists or reads the file. No time is given, and nothing is said about a refused login in particular. So the test does this:

1. It checks that a copy arrives before the outage, and fast enough: within a third of the ten seconds below. Otherwise the result is `INCONCLUSIVE`, because a missing copy would prove nothing.
2. During the outage it makes the changes and watches for ten seconds that none gets through. If one does, the result is `INCONCLUSIVE` with `outage_not_as_planned`.
3. After the outage it watches only `cl2miniossl` for five minutes. Then it also asks `cl1miniossl`, as a client would, for five more minutes.

A change that arrives only in the second part still passes, because AIStor documents that behavior. The top of the report says which it was. **That matters for production:** files that nobody reads would then wait for the scanner. The test asks `cl1miniossl` nothing about the files before that, so it does not look at what that cluster says about the copies during the outage.

**Still open:** whether a refused login is treated like an unreachable cluster.

### Run one

In a first terminal, with a directory that does not exist yet:

```sh
.venv/bin/python tools/no_internet.py --profile <profile> --outage-tool -- \
  --cluster cl2miniossl --control <new directory>
```

When it says `ready`, start the test in a second one, with everything a [high-risk run](../guides/operator-guide.md#confirm-a-high-risk-run) needs and `--outage-control <new directory>`.

### Result of the outage tests

On 2026-12-28, one run each, from `cl1miniossl` to `cl2miniossl`, both with AIStor `2026-09-19T17:05:25Z`, framework `0.1.0+027e02729287`. The login was disabled for 16 seconds each time. Both tests **passed**: nothing was lost, all copies were correct, and cleanup left both buckets empty. But in each run **one of the changes did not arrive within five minutes**. It was there within 0.2 seconds after the test had listed and read the files on `cl1miniossl`.

| Run | Change, in the order it was made | Seen on `cl2miniossl` after the outage |
|---|---|---|
| `REPL-BKT-006` | Overwrite `before.txt` | **Only after asking**, at 300 s |
| | New file `during.txt` | By itself, at 69 s |
| | New file `larger.bin` | By itself, at 69 s |
| `REPL-BKT-011` | New file `during.txt` | **Only after asking**, at 300 s |
| | Changed tags | By itself, at 59 s |
| | Permanent delete of a version | By itself, at 59 s |
| | Delete marker | By itself, at 79 s |

The times are when the test first saw the change; it looks about every ten seconds.

- **What it means.** After a short outage the second cluster can stay behind for longer than five minutes, without an error on the client's side, until something reads or lists the file on the first cluster or the scanner finds it. How long that takes without help is not known. AIStor documents the retry on access, but gives no time.
- **What it does not prove.** Both times it was the first change made during the outage. Two runs are too few to call that a rule, and the cause is not known.
- **To do before production relies on it:** repeat both tests, and measure once how long a change waits if nobody asks for the file ([test built](#the-longer-test)).

### The longer test

**Status:** `REPL-BKT-012` was built on 2026-12-28, tried only locally, [reviewed](../reviews/phase-1b-safety-self-review.md) by a separate agent, and fixed. The owner then allowed one run on the real clusters: it [passed](#result-of-the-longer-test).

It asks the open question above: how long does a change wait if nobody asks for it?

1. It checks that a copy arrives quickly, as the other outage tests do.
2. During an outage of less than a minute it writes six new files, one after another. That also shows whether it is again the first one that waits.
3. It then watches only `cl2miniossl`, for up to **24 hours**, and stops as soon as all six are there. It looks at least every ten seconds in the first ten minutes, and every minute after that. Errors of the second cluster, for example during a restart, do not end the wait; half an hour without one good answer does. If the last look fails, it is repeated for five minutes.
4. If something is still missing, it asks `cl1miniossl` about the files, as the other tests do, and then compares all copies.

The top of the report has a table with the time of every file: when it was last found missing, when it was first seen, and whether `cl1miniossl` had been asked before. The times are stored after every look, so a stopped or killed run keeps them. `REPL-BKT-006` and `REPL-BKT-011` now have this table too.

**A pass does not mean "fast".** The test passes if everything arrives in the end, even after asking, because AIStor documents no time. The table is the result.

**Before a run:**

- Nothing else may list or read `avf-repl-oneway` on `cl1miniossl` during the wait: no `mc ls`, no other test, no browser console. That would trigger the copy and make the result worthless, and the test cannot notice it.
- No other test can use the two clusters from this framework in the meantime.
- Start it in `tmux`, or with `nohup`, so that it does not depend on a login. One stop signal (`kill <pid>`) ends the wait within about a second; the test then cleans up. That can take up to five minutes for each file that has not arrived, so half an hour for all six. After a crash or a second signal, `reconcile` cleans up.
- The outage tool is needed only for the first minutes and then ends by itself.

### Result of the longer test

On 2026-12-29 (local time), one run, `cl1miniossl` to `cl2miniossl`, both with AIStor `2026-09-19T17:05:25Z`, framework `0.1.0+b400a3494dfa`. It **passed** after less than four minutes: all six files arrived by themselves, unchanged, and cleanup left both buckets empty. The login was disabled for 16 seconds. During the wait the framework sent 133 requests, all to `cl2miniossl`.

| File, in the order written | Last found missing after | First seen after |
|---|---|---|
| `change-3.txt` | 4 s | 6 s |
| `change-2.txt` | 50 s | 60 s |
| `change-1.txt`, `change-4.txt`, `change-5.txt`, `change-6.txt` | 191 s | 201 s |

Five more runs followed at once, all within six minutes, with the same releases and framework version. All **passed** and cleaned up. All 30 files arrived by themselves within 50 seconds. When each file was first seen, in seconds after the outage:

| Run | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---|---|---|---|---|---|
| First | 201 | 60 | 6 | 201 | 201 | 201 |
| Second | 6 | 6 | 4 | 29 | 29 | 4 |
| Third | 39 | 40 | 20 | 40 | 20 | 20 |
| Fourth | 20 | 29 | 29 | 29 | 20 | 20 |
| Fifth | 29 | 40 | 40 | 50 | 29 | 30 |
| Sixth | 29 | 39 | 29 | 29 | 39 | 40 |

The pause between two looks grows to ten seconds, so a file can have been there up to ten seconds earlier.

With the two runs of 28 December that makes eight short outages with 43 changes: 41 arrived by themselves, 30 of these in the last five runs within 50 seconds and the others within 201, and two had not arrived after 300 seconds.

- **What it shows.** After a short outage, changes recover without help, usually within a minute, but at very different times and not in the order in which they were made. It is not simply the first change that waits.
- **What stays open.** The longest possible wait. The two long waits did not happen again, and their cause is not known. The five runs were made directly after each other, so they say little about other times of the day, load, larger files, a longer outage or a broken network.
- **For production.** Do not take the second cluster as complete after a fixed time. Before a planned switch, compare the two clusters or list the files on the first one, which also makes it try again.

## Order of work

1. *Done.* The owner answers the questions below.
2. *Done.* Step 0: build versions against the stand-in, review, then run on `cl1miniossl`.
3. *Done.* Prepare `cl2miniossl`: user, attestation, probe, [full run](core-s3-plan.md#result-on-the-second-cluster).
4. Build step 1 against the stand-in (*done*), then an independent review and fixes (*done*).
5. Set up the buckets, user and rule ([commands](../operations/replication-setup.md)) and run step 1 (*done*). Then step 2 in the same way.

Each contact with a cluster needs the owner's go-ahead.

## Decisions for the owner

Answered on 2026-12-27.

1. If someone permanently deletes a version on one production cluster, should the copy on the other disappear too? AIStor's default is yes; AWS never does it. **Yes.** The second cluster then does not protect against a mistaken or malicious permanent delete; Object Lock is the feature meant for that.
2. Will production replicate one way or both ways? **One way.** Step 2 therefore has a low priority.
3. Are fixed buckets and rules, set up by hand, acceptable? **Yes.**
4. May `cl2miniossl` be used from this same host? **Yes**; the rule of one runner host per cluster still holds.
5. Is five minutes the right limit? **Yes.**
