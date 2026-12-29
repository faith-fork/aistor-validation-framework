# Phase 1B safety code: author self-review

- **Code:** branch `phase-1b-safety-foundations`
- **Reviewer:** Claude Code, which also wrote the code, 2026-12-26
- **Status:** approved by the project owner on 2026-12-26 at `2aadf25` ([decision](#decision)), after three reviews by a separate Claude agent. Codex is no longer available.

The checks attacked the running program instead of re-reading it. Each defect has a test that failed before the fix.

| Severity | Defect | Fix |
|---|---|---|
| High | A known secret containing characters such as `&` or `"` was not redacted inside JSON, XML or HTML. S3 errors are XML | Known secrets are matched in escaped and encoded forms |
| Medium | A closed terminal (SIGHUP) killed the run and left its resources behind | SIGHUP now cancels and cleans up; `nohup` is respected |
| Medium | Exporting into the run's own directory succeeded and damaged the original evidence | Refused, including through a link |

Attacked without finding a defect: SIGTERM, a full output device, and one process kill around every file write.

Not covered: real AIStor, real network timeouts, power loss, clock changes during a run, and network filesystems.

## Review by a separate Claude agent

It worked at `6ec759e` in its own copy, without seeing the author's conversation, and recommended **changes** to both the code and Phase 0D. It is less independent than another reviewer, because it is also Claude. The author confirmed every finding, and wrote a failing test before each code fix (`tests/test_review_findings.py`).

| ID | Severity | Defect | Fix |
|---|---|---|---|
| H1 | High | A name conflict caused by our own create left the bucket behind and reported nothing to clean | Decide by the marker; without one, `UNKNOWN` |
| H2 | High | Reconcile accepted missing or altered files and issued a fresh, valid manifest, even a false clean pass | Verify first, digests in state and evidence, permanent `INCOMPLETE` |
| M1 | Medium | The scenario could delete, and pass, an object with another marker | One delete function that checks registry and marker |
| M2 | Medium | Export could damage another run | Refuse the output directory and any run or package |
| M3 | Medium | Credentials inside XML, escaped JSON, nested URLs, PEM and quoted text passed redaction | Broader patterns, applied before and after URL handling |
| M4 | Medium | Several safety checks had no test | Tests added; each check was switched off to confirm that a test fails |
| L1-L6 | Low | Permanent `MISSING`, over-redaction, unusable alias, half-finished reconcile, reused run directory, lock directory at boot | Fixed or documented |
| D1-D5 | Medium/Low | Gaps and contradictions in the Phase 0D documents | [Resource states](../design/execution-and-dependencies.md#resource-states), retention for unfinished runs, restriction record, risk levels |

## Second review by a separate Claude agent

At `d078ed0`, covering the fixes above, the S3 adapter and its connection. It again recommended **changes** to all three parts. Every finding was confirmed, and tested first in `tests/test_second_review.py`.

| ID | Severity | Defect | Fix |
|---|---|---|---|
| H-1 | High | A bucket that still existed could be reported as deleted, with a clean pass | Only a 404 to `HeadBucket` means gone |
| M-1 | Medium | Reconcile did not check the target first | The same check as a run, before any change |
| M-2 | Medium | Redaction could take minutes on hostile text | Linear patterns and a length limit |
| M-3 | Medium | Files in `~/.aws/models` and some variables still changed the client | Own data path only; dangerous variables refused |
| M-4 | Medium | Evidence could give a failed request an earlier request's ID | Cleared before each request |
| M-5 | Medium | Reconcile restarted the 7 days | The end is the last activity before the stop |
| L-1, L-2, L-4 to L-9 | Low | Error classification, odd successes, directory sync, damaged settled runs, more credential shapes, missing tests, record formats | Fixed |
| L-3 | Low | No total limit on slow or large error bodies | **Not fixed**; documented as a known limit |

## Final review by a separate Claude agent

At `1546210`. No Critical or High finding. It recommended **approving** the safety code and Phase 0D, and **changes** to the S3 adapter.

| Severity | Finding | Result |
|---|---|---|
| Medium | A create that worked but was answered with a refusal was recorded as never created | After a refusal, the framework looks; anything unclear stays `STATE_UNKNOWN`. A server fault never counts as a refusal |
| Medium | The credential steps could not produce the restriction record | Command added that shows only the status and request ID |
| Low | Setup commands did not stop; secrets left after removal; record allowed two different operations; access key name redacted ordinary text; stray file | Fixed |
| Low | Some credential shapes pass redaction; deleted objects in versioned buckets count as gone | Documented as known limits |

The changes made after `1546210` have been checked only by their author.

## Decision

| Reviewer | Commit | Decision | Date |
|---|---|---|---|
| Project owner: safety code and S3 adapter | `2aadf25` | APPROVE | 2026-12-26 |

This does not approve Phase 1B as a whole or authorize a cluster run.

## Added after the approval

The path to a real cluster: profile endpoint, credential file, deployment ID check, credential limit check, the gate in the engine, `check-target` and the probe scenario. Tested in `tests/test_real_target.py` against an https server on this machine.

A separate Claude agent reviewed it at `250f246` and requested **changes**. It found no way past the gate, no wrong deletion and no leak.

| ID | Severity | Finding | Result |
|---|---|---|---|
| 1 | Medium | A failed second create was reported as a product failure, and its cause was hidden | Only a successful answer is discarded; other failures are `INCONCLUSIVE` with their cause |
| 2 | Medium | If the tag is ignored, the repeated create was never tried | It is tried before stopping |
| 3 | Low | `FAIL` of the probe read as a product defect | Own reason, `ownership_rule_not_supported`, and documented |
| 4 to 6 | Low | Overclaim about the credential check; outdated developer guide; missing profile fields | Corrected |
| 7 | Low | Export needs the credential file | Documented order: export, then remove |
| 8, 9 | Low | Two checks without a test; one malformed credential file crashed | Fixed |

The owner authorized the first probe run once these fixes were made. A third review, at `b6a86b8`, covered those fixes and the change to tag buckets after the create. It found no wrong deletion under a realistic name and no false clean pass, and requested **changes**.

| ID | Severity | Finding | Result |
|---|---|---|---|
| 1 | High | Metadata names were compared case-sensitively, so the framework might not recognize its own object | Compared without case |
| 2 | Medium | No instructions for a leftover object | Added to the operator guide |
| 3 | Medium | A versioned bucket was not detected; a hidden object was recorded as deleted | Detected; the run stops and lists the object |
| 4 | Low | A bucket that was seen and then removed by hand was recorded as never created | Recorded as `MISSING` |
| 5 | Low | Probe failures had the wrong reason | Corrected |
| 6, 7 | Low | ADR-0007 claimed too much; documents contradicted each other | Corrected |

The owner chose to run the object test before the object scenario, its probe requirement (`f5f37f0`) and these fixes had been independently reviewed.

A fourth review, at `d9e6453`, covered them. It found no wrong deletion, no leak and no false clean pass, and requested **changes** to the code, to ADR-0007 and before closing Phase 1B.

| ID | Severity | Finding | Result |
|---|---|---|---|
| M1 | Medium | After removal by hand, a stored object could become `NOT_CREATED` and cleanup `SUCCEEDED` | It becomes `MISSING`; the guide is corrected |
| M2 | Medium | No test failed when the repeated-create check was removed | Test added |
| M3 | Medium | The exit evidence is not in the repository | Exported and [recorded](../testing/phase-1b-entry-plan.md#evidence) |
| L1 | Low | An object run did not name its probe run | Recorded with its manifest digest |
| L2 | Low | The probe requirement can be forged | More conditions are checked; the limit is documented |
| L3 | Low | A damaged probe directory could crash or block the run | Refused |
| L4 | Low | A hidden object could count as deleted | It becomes `MISSING` |
| L5, L7 | Low | `null` version IDs; quota refusals | Comment corrected; quota documented as a limit |
| L6 | Low | Checks without a test | Tests added |
| L8, L9 | Low | Format rule unclear; outdated documents | Corrected |

These latest fixes were checked only by their author. The owner accepted ADR-0007 afterwards, on 2026-12-26.

A fifth review, by a separate Claude agent at `dc52f2c`, covered the fixes in `00323bc`, the core S3 tests and the policy display. It found no wrong deletion, no leak and no way to run an unreviewed scenario on a real cluster, and requested **changes**.

| ID | Severity | Finding | Result |
|---|---|---|---|
| M1 | Medium | An unanswered overwrite that lands late brought back an object recorded as deleted | The change is recorded before it is sent; the object counts as deleted only once its bucket is gone |
| M2 | Medium | Conditional reads were checked by status only | Content is compared too, and an ETag is required |
| M3 | Medium | A field renamed in `00323bc` made some older runs unrecoverable | The old name is read |
| M4 | Medium | A deeply nested policy stopped the run before cleanup | Depth is limited; the policy is made safe before it is kept |
| L1 | Low | Parity was stated for incomplete runs | `UNKNOWN` |
| L2 | Low | Listings: end marker and count unchecked; a split listing would fail | Pages are followed to the end; the count is checked |
| L3 | Low | An error inside a 200 copy answer was recorded as status 500 | The status as sent is recorded; a refusal is a permission problem |
| L4 | Low | A later connection error hid a failed check | The failed check decides |
| L5, L6 | Low | Policy text; outdated documents; no steps to change the policy | Corrected and added |
| L7 | Low | A test failed at times under load | Corrected |
| - | - | 19 checks without a test | Tests added; one redundant check removed |

These fixes were checked only by their author. The owner asked for the five tests to run on `cl1miniossl` once they were made.

A sixth review, by a separate Claude agent at `35851dd`, covered the fixes above and the multipart tests. It recommended **approving** the changes up to `a07e54b`, found nothing that puts the batch A results in doubt, and requested **changes** to the multipart tests.

| ID | Severity | Finding | Result |
|---|---|---|---|
| M1 | Medium | An unfinished upload could be left behind and reported as deleted, because the stand-in refused to delete such a bucket and a real cluster may not | A list must say that it is complete; a refused completion keeps the upload open; cleanup aborts what it has seen; a bucket is kept until its uploads are resolved |
| M2 | Medium | A server fault was reported as a difference from AWS | Only a clear refusal is an observation |
| L1 | Low | A successful answer that could not be read was a product error | An unexpected answer |
| L2 | Low | The steps to change the policy failed on second use | Corrected, with a restore command |
| L3 | Low | The permission to cancel is not checked first | Documented; `S3-MPU-002` runs first |
| L4, L5 | Low | Outdated documents; one citation | Corrected |
| - | - | 14 changes that no test noticed | Tests added or redundant checks removed. Three are covered by a second check |

These fixes were checked only by their author.

A seventh review, by a separate Claude agent at `376a0cd`, covered these fixes, `run-all`, the network block and the release comparison. It approved the network block and allowing the multipart tests, and requested **changes** to the rest. It found nothing that contradicts the recorded results, but did not see their evidence.

| ID | Severity | Finding | Result |
|---|---|---|---|
| 1 | High | `run-all` ignored a stop signal that came during cleanup and went on | One signal handler for the whole sequence; it stops before the next test, exit code 130 |
| 2 | High | Wrong data was hidden behind "evidence rejected" if a later test could not check its target | The first known cluster facts are kept; a stopped run may know less |
| 3 | Medium | A summary with a test or a time edited was accepted | Every test must be listed; times and completeness come from the evidence |
| 4 | Medium | After an unanswered completion, an upload missing from the list was called deleted | Only the finished object, or a cancel that was seen to work, ends it; otherwise the bucket is kept |
| 5 | Medium | A wrong status counted as wrong data, and lost data did not count | Content is checked separately; a stored file that is not found is a data failure |
| 6 | Medium | An incomplete or mixed-release first run could give "no regression" | Review, or not comparable |
| 7 | Medium | Changed framework code was not noticed | The recorded version includes a digest of the code |
| 8 | Low | The network block accepted addresses that embed a public one, and left its test socket open | Only private ranges; closed |
| 9 | Low | A simulated comparison was not marked on the command line; a killed test was called "not reached" | Both shown |
| 10 | Low | Nine removed checks that no test noticed | Tests added |
| 11 | Low | Outdated documents | Corrected |

These fixes were checked only by their author.

An eighth review, by a separate Claude agent at `929419a`, covered the fixes for the seventh review and the seven edge-case tests (batch C). It recommended **approving both after fixes** and found no case that deletes something in a bucket this run does not own.

| ID | Severity | Finding | Result |
|---|---|---|---|
| H1 | High | A bucket or upload could be left behind and called "not created" if the service refused both the create and the question about it | Only an object may be called absent by a refusal, because its bucket then cannot be deleted; a bucket or upload stays unknown |
| M1 | Medium | Wrong data that was seen was not recorded if a later request failed | Recorded in every case, in three tests |
| M2 | Medium | The report said that a link returned the right content although it had not opened | The file itself is then read, and that is what is reported |
| M3 | Medium | Writing with a reading link could be refused for its extra headers only | The link names these headers, and must open the file with them |
| M4 | Medium | Several new checks, and three from the last fixes, had no test | Tests added |
| M5 | Medium | A test that failed before hid new failures in a comparison | A newly failing check blocks, if it certainly passed before |
| L1 | Low | A cancel before the first test ended in an error | Exit code 130, nothing written |
| L2 | Low | Listings that never end were accepted | They fail |
| L3 | Low | An unconfirmed upload with a link counted as lost data | An unexpected answer |
| L4 | Low | The extra name in a multi-delete is not registered | Text corrected; **the owner has not decided yet** |
| L5 | Low | The source for the error code of a damaged upload was doubtful | The check was removed |
| L6 | Low | The report showed a wrong command for bucket-wide listings | Corrected |

These fixes were checked only by their author. The owner accepted L4 on 2026-12-27, and agreed to a list of [known differences](../operations/upgrade-regression.md#known-differences), so that one failing test does not keep every comparison at `REVIEW`. That list was checked only by its author.

A ninth review, by a separate Claude agent, covered `929419a..987a1a8`: the fixes above, the approval of batch C for a real cluster, and the known differences. It **approved the fixes and the code of batch C**, and the known differences **after fixes**. It ran the full suite and removed 53 conditions one at a time; five went unnoticed.

| ID | Severity | Finding | Result |
|---|---|---|---|
| H1 | High | A comparison said "no regression" for a listed result although the check had passed on the old release, if the old run then ended early or failed otherwise | The first run must show only accepted failures too; otherwise the result needs review |
| M1 | Medium | A change of the undocumented listing order alone can block an upgrade | [Documented](../operations/upgrade-regression.md#known-differences); the check is unchanged |
| L1 | Low | No test noticed if any failed question, instead of a refusal, showed that an object is absent | Test added |
| L2 | Low | The explanations did not name the release, and one was not exact | Corrected |
| L3 | Low | A check that caused `BLOCKED` was still shown as accepted | The page adds that it passed before |
| L4 | Low | The plan and handoff were outdated, and called later fixes reviewed | Corrected |
| L5 | Low | A check recorded twice could stand in for one that was never made | Names are counted |
| L6 | Low | Two more removed conditions that no test noticed | Test added for one; the other, a cancel check, was redundant and is removed. A test now covers cancelling there |

`cl1-all-4` is not affected: both tests failed there exactly as listed. These fixes, and the tenant isolation tests, were checked only by their author.

A tenth review, by a separate Claude agent, covered `ef1e765..2dc4d84`: the tenant isolation tests and the fixes above. It **approved the fixes**, and the tenant tests **after fixes**. It found no unsafe delete, no leaked secret and no way past the gate for real clusters.

| ID | Severity | Finding | Result |
|---|---|---|---|
| H1 | High | If one of the framework's own requests around an attempt was refused, that counted as "tenant refused", also when the attempt was never sent | Only the tenant's own request counts; anything else ends the test without a verdict, and what already worked is recorded |
| H2 | High | A server that refuses but does the work anyway was not noticed in six cases | After each refused attempt that would create something, the framework checks that nothing appeared |
| M1 | Medium | After a lost answer to a change of bucket settings, `reconcile` could never finish | It can after the settle period, once the bucket is gone |
| M2 | Medium | Unclear refusals counted as "access denied": server information, `../`, a refusal inside a success, and an answer without a reason | They give no verdict |
| M3 | Medium | Some credentials were checked only before or only after the attempts | Before and after |
| M4 | Medium | Two texts claimed more than is tested | Corrected |
| L1 | Low | Swapped credentials of the reader and keeper were not noticed | The user name is checked |
| L2 | Low | One check had two descriptions | Renamed |
| L3 | Low | `reconcile` needed the tenants' credential files | It does not any more |
| L4 | Low | An empty list of buckets counted as "hidden" | It gives no answer |
| L5 | Low | The owner's copies stayed in one bucket | They cross two |
| L6 | Low | One comment was wrong | Corrected |
| L7 | Low | The plan did not say which file names the policies cover | Added |
| | | Many removed conditions that no test noticed | Tests added, also for the policy files |

While testing these fixes, the author found that wrong content read by a tenant was not recorded if a later request failed. That is fixed too. All of these fixes were checked only by their author.

An eleventh review, by a separate Claude agent, covered `82c201c..f66daf3`: the versioning tests, their cleanup and the replication plan. Verdict: **approve after fixes**.

| ID | Severity | Finding | Result |
|---|---|---|---|
| H1 | High | If the bucket had lost its mark and the newest version was ours, cleanup also deleted other people's versions and delete markers of that name | The bucket and every version must carry the same mark; otherwise nothing is deleted |
| H2 | High | A connection that broke in the middle of a file counted as wrong content, which blocks a release | The announced length is checked in every read, also in two older ones |
| M1, M2 | Medium | `S3-VSN-001` passed although the old content was lost, and lost versions there were not a data failure | It reads all three versions, as a data check |
| M3 | Medium | The bucket was not listed before its delete if the run had stored nothing in it yet | The request for versioning is noted first, and the list depends on that |
| M4 | Medium | `S3-VSN-002` did not compare the delete marker in the list with the one that the delete had reported, and then deleted it | Compared before it is touched |
| M5 | Medium | A missing version or lost metadata ended as a fault of the framework | Both tests check this before the first delete |
| M6 | Medium | Gaps in the replication plan: `Deny`, delete markers, `FAILED` copies, way out for the operator | Added to the plan |
| L1-L3 | Low | Four removed conditions that no test noticed; the stand-in answered for a missing bucket | Tests added; the stand-in says "not found" |
| L4-L7 | Low | One wrong comment, three unclear texts | Corrected |

These fixes were checked only by their author.

A twelfth review, by a separate Claude agent, covered `2762fa9..b46ec1f`: the one-way replication tests. Verdict: **changes required**. It found no way to delete something that is not the run's own, and no route to a real cluster.

| ID | Severity | Finding | Result |
|---|---|---|---|
| H1 | High | Files were waited for one after another, and each clock started with its own wait. A copy could take 15 minutes and pass, with a recorded time that was too short | The clock starts just before the write, and all files are waited for together |
| M1 | Medium | Late or missing copies were not compared, but the checks on content, metadata and tags passed | Late copies are compared. If a copy is missing, these checks are left out and the test fails as "not in time", not as lost data |
| M2 | Medium | Cleanup could delete a copy while the source still had the version. No later reconcile could then finish | Nothing is deleted at the destination unless the source is empty |
| M3 | Medium | Files that someone else had removed could be recorded as deleted by the run | Ownership and existence are checked before the record says that a delete was sent |
| L1 | Low | Only one of three tests checked the `REPLICA` mark | All three do |
| L2 | Low | `REPL-BKT-003` deleted before the source reported `COMPLETED` | It waits, and stops otherwise |
| L3 | Low | The documents told the operator to delete "listed versions", but no file lists any | Corrected: the run's files name the bucket and key |
| L4 | Low | Two removed conditions and a valid probe of the second cluster had no test | Tests added |

Not changed: run IDs that start with `repl` are refused for `reconcile` and `export` too. These fixes were checked only by their author.

A thirteenth review, by a separate Claude agent, covered `2762fa9..623e520`: the fixes above, the high-risk confirmation and the replication of files uploaded in parts. Verdict: **changes required**. It confirmed the earlier fixes, except that H1 and M3 each had one more path (M2 and L2 below). It found no way to delete something that is not the run's own, and no way to start a high-risk test on real clusters without a valid confirmation.

| ID | Severity | Finding | Result |
|---|---|---|---|
| M1 | Medium | If the answer to an upload's completion and then to its abort got lost, the upload stayed `MISSING` for ever, although the run had aborted it. Older tests with one cluster had this too, and then kept their bucket | The abort is noted before it is sent |
| M2 | Medium | A tag change or delete seen after the five minutes still passed | It fails, like a late copy |
| M3 | Medium | A lost or late copy, or wrong metadata and tags, was not reported if a later request failed | What was already wrong is recorded first |
| L1 | Low | A version that appeared between the last check and the delete was deleted on the source before it was copied | Only versions just found to be copied are deleted |
| L2 | Low | After a refused or unsent delete, files that someone else removed counted as deleted by the run | Both records keep their earlier state |
| L3 | Low | `confirm` accepted runs that could not start: different releases, or a too small size limit | Refused; the guide says that only `run` checks the probe runs |
| L4 | Low | Copies could be deleted on the second cluster while it was still receiving one in parts | Checked before that delete and at the end |
| L5 | Low | Three safety conditions had no test | Tests added |
| L6 | Low | The replication plan contradicted itself about the review | Corrected |

These fixes were checked only by their author: all 630 tests passed, and each of 18 removed safeguards made a test fail. The reviewer's interruption sweeps were repeated against the local servers. All 763 single stops (`REPL-BKT-003`, and `REPL-BKT-010` with and without a lost completion) and all 552 double stops (`REPL-BKT-010`) ended correctly. A stop before the first run file exists leaves nothing to clean up, and `reconcile` then refuses.

A fourteenth review, by a separate Claude agent, covered `7027c47` and the whole path of the four replication tests on real clusters. Verdict: **fit after the first two fixes below**. It confirmed eight of the nine earlier fixes, L2 only for replicated files, and did not match the tests of L5 to their conditions. It found no way to delete something that is not the run's own, or a version on the first cluster before its copy is proved, and no way to start such a test without a matching confirmation.

| ID | Severity | Finding | Result |
|---|---|---|---|
| M1 | Medium | If the first cluster goes on listing a permanently deleted version until its delete was copied, `REPL-BKT-003` failed as a product error and every cleanup failed. Whether AIStor does this is not known | Both wait for it, and `REPL-BKT-003` has its own check |
| M2 | Medium | Once replication tests are allowed on real clusters, `run-all` would have included them and never been complete | They are left out |
| L1 | Low | A used confirmation worked again with another output directory | Bound to the output directory. Deleting the run directory still frees it, which the design now says |
| L2 | Low | The setup check accepted a rule without permanent deletes, or with a `Role` that names another target | Both are refused |
| L3 | Low | After a refused abort, an upload that someone else ended counted as deleted by the run | The record keeps its earlier state |
| L4 | Low | Two safety conditions had no test | Tests added |

These fixes were checked only by their author: all 640 tests passed, and each of 12 removed safeguards made a test fail. A run was stopped once at each of 884 points (`REPL-BKT-003`, with and without a slow first cluster, and `REPL-BKT-010` with a lost completion). Apart from the stop before the first run file, which leaves nothing, all ended correctly.

A fifteenth review, by a separate Claude agent, covered `5c0e3f7` (the two outage tests and the tool that makes the outage) and the fixes above. Verdict: **the tool must not run on a real cluster before finding 1 is fixed, and findings 2 to 5 come before a pass counts as evidence**. It confirmed four of the six earlier fixes; M1 was incomplete (9 below), and it did not match the tests of L4 to their conditions. It found no way to delete something that is not the run's own, or a version on the first cluster before its copy is proved.

| No. | Severity | Finding | Result |
|---|---|---|---|
| 1 | High | The tool could end without a word and leave the login disabled: closed terminal, lost pipe, Ctrl-\, Ctrl-Z, or an answer of `mc` that is not text | Printing can no longer fail, every `mc` error is caught, these signals are handled, and the login is enabled in a step that no error can skip |
| 2 | Medium | If copies are slow anyway, an outage without effect could pass | The copy made before must arrive within a third of the watching time, or the result is `INCONCLUSIVE` |
| 3 | Medium | The test asked the first cluster about the files before the end of the outage, which can itself cause a new try; and a pass that needed such help was easy to miss | It asks only after the five minutes, and the top of the report says how the copies arrived |
| 4 | Medium | `REPL-BKT-011` passed with a wrong new file, with content damaged by a tag change, and with a deleted version that came back | All are compared, and every change is looked at once more at the end |
| 5 | Medium | If the end of the outage was not confirmed, that replaced the real result | The first problem is kept. A second Ctrl-C no longer waits |
| 6 | Medium | A request to disable that failed but took effect later went unnoticed | The tool watches for 15 more seconds and enables the login again |
| 7 | Low | The test could miss that the tool had ended the outage by itself | The tool says so before it enables the login |
| 8 | Low | A tool that is gone still counted as ready | It holds a lock that the test checks |
| 9 | Low | Cleanup did not wait if the first cluster listed a version but gave no answer about it | It waits |
| 10 | Low | Ten safeguards had no test | Nine have one. The check of what the first cluster says during the outage was removed instead (3) |
| 11 | Low | The tool ran outside the network block, and no document said so | It runs inside: `no_internet.py --outage-tool` |

Not taken over from finding 2: the status that the first cluster reports during the outage is not recorded, because asking for it can cause a new try.

These fixes were checked only by their author: all 683 tests passed, and each of 30 removed safeguards made a test fail. A run was stopped once at each of 1,234 points (545 for `REPL-BKT-006`, 689 for `REPL-BKT-011`); apart from the stop before the first run file, which leaves nothing, all ended correctly.

A sixteenth review, by a separate Claude agent, covered `1813a61` (the fixes above), `593abbf`, `e09f202` and `a0cdaad` (`REPL-BKT-012`). Verdict: **the tool must not be used again before finding 1 is fixed; `REPL-BKT-012` may run on the real clusters after findings 1 and 2**. Of the eleven fixes above it found 1 incomplete, 6 and 7 with a gap each, and the others fixed, some of them only by reading. It found no way to delete something that is not the run's own, or a version on the first cluster before its copy is proved, and no request to the first cluster during the wait.

| No. | Severity | Finding | Result |
|---|---|---|---|
| 1 | High | A terminal stopped with Ctrl-S, or a full pipe, froze the tool while the login was disabled, without a time limit | Another thread writes the messages, and the tool waits for it for one second at most |
| 2 | Medium | One server error or refusal within 24 hours ended the wait, and a 500 counted as a failure of the product | No single error ends it |
| 3 | Medium | A request to disable that took effect after more than 15 seconds went unnoticed | The tool watches for three minutes, and says that the user must be checked again later |
| 4 | Medium | After a crash, the time when a file was last found missing was lost | Stored after every look |
| 5 | Low | The limit was a number of failed looks, so in the first minutes a short absence ended the wait | Half an hour since the last good answer |
| 6 | Low | If the tool could not announce that it ends the outage by itself, the test believed that all went as planned | It then does not confirm the end either |
| 7 | Low | If only the last look failed, the first cluster was never asked | The last look is repeated for five minutes |
| 8 | Low | Two safeguards had no test | Tests added |
| 9 | Low | A lost tool did not lead to a warning about the login, the time for each `mc` answer had no upper limit, and the plan gave a too short time for cleanup | The report and the command say what to check; at most 60 seconds; corrected |

These fixes were checked only by their author: all 699 tests passed, and each of 16 removed safeguards made a test fail. The three outage tests were stopped once at every point, 2,131 stops in all; apart from the stop before the first run file, which leaves nothing, all ended correctly.

A seventeenth review, by a separate Claude agent, covered `12e2d82` (`IAM-TEN-008`, `IAM-TEN-010`, `IAM-TEN-011`). It also tried the requests for access keys on a real, unlicensed AIStor server on this host, without a network. Verdict: **the tests must not run on a cluster before findings 1 to 6 are fixed; after that they may, on a dedicated lab cluster, one at a time**. It found no way to delete a key without the run's mark

| No. | Severity | Finding | Result |
|---|---|---|---|
| 1 | High | AIStor refuses a key that lives 15 minutes, so `IAM-TEN-010` would have called a correct cluster faulty | 16 minutes |
| 2 | High | AIStor goes on listing a key that has ended, so the cleanup would have failed | `EXPIRED` if its listed time is over and AIStor does not answer for it |
| 3 | High | `reconcile` with another tenant's credential called a live key "not created" | The credential must be that of the key's owner |
| 4 | Medium | A key that was made although the answer said "refused" was missed in two checks | Both look for it |
| 5 | Medium | Unrelated errors, such as "too many requests", counted as a refused policy | Only five known codes count |
| 6 | Medium | If AIStor ignores the request for another user, that was called an isolation failure | `INCONCLUSIVE` |
| 7 | Medium | A login with a wider policy passed even if it worked nowhere | It must work in its own tenant |
| 8 | Medium | Clocks that differ decided the result for a key that ends | `INCONCLUSIVE` above five seconds |
| 9 | Medium | `mc` repeats a request; "name taken" was then called a product failure | Treated as a lost answer |
| 10 | Medium | 17 safeguards had no test | Each has one, except two that could never apply and were removed |
| 11 | Low | The report named the wrong user for one request, and listed logins that were never given; "unknown user" and a list of the caller's own keys counted as failures; `mc` also trusted the system's authorities; some texts were wrong | Fixed |

Three low findings stay as they are. If tenant C may neither make nor list keys, a skipped test reports a failed cleanup, because nothing could be verified. After `kill -9`, `mc` can go on for about 90 seconds and leave a private directory without secrets. The size of an answer of `mc` is checked only after it was read.

These fixes were checked only by their author: all 769 tests passed, and each of 56 removed safeguards made a test fail. The three tests were stopped once at each of 620 points around a request for a key or login and a write of a run file. No access key was left behind. Apart from the stops before the first run file, which leave nothing, and those before a new bucket has its mark ([ADR-0007](../decisions/ADR-0007-bucket-ownership-marker.md)), all ended correctly. The requests for keys were repeated with the framework's own code on the local AIStor server; findings 1, 2 and 9 were confirmed there.

An eighteenth review, by a separate Claude agent, covered `71306bc` (`tools/identity_changes.py`, `IAM-TEN-006`, `IAM-TEN-007`, `IAM-TEN-012`). It tried them only against the stand-in. Verdict: **not on a cluster before findings 1 to 6 are fixed and the fixes checked by someone else; after that it saw no safety reason against one confirmed run at a time on a disposable lab cluster**. It found no way to change or remove something the tool did not make, and no leaked secret.

| No. | Severity | Finding | Result |
|---|---|---|---|
| 1 | High | If the tool ended early, the refusals caused by its cleanup were reported as a failure of the product | A refusal is noted only after the tool is seen to be still at work |
| 2 | High | So were refusals of everyone, including the tenant that nobody changed | Noted only after that tenant's request worked |
| 3 | Medium | A credential that nobody touched could stop with an unknown error, and the test passed | It must still work at the end of each watch |
| 4 | Medium | With an alias that now leads to another cluster, `--finish` said that everything is removed | The record holds the deployment ID |
| 5 | Medium | Lists that differ or could not be compared were a failure of the product | `INCONCLUSIVE`, after three looks. The owner agreed |
| 6 | Medium | Tool and test could use different clusters | The deployment ID is compared |
| 7 | Medium | 13 safeguards had no test | Each has one, except two that another check already covers and that were removed |
| 8 | Low-medium | "The group's `Deny` wins" did not show that the user's own `Allow` worked | It is now the user's only right at that time |
| 9 | Low | After a step that took too long, the user stayed until the tool's time was up | The test still asks for the end |
| 10 | Low | A strange answer could end the cleanup | It is tried again |
| 11 | Low | Two unclear cases were reported as an error, or as a failure of the product | `INCONCLUSIVE`, or counted as a refusal |
| 12 | Low | `reconcile` said nothing about a tool that may still have work to do | It does, and the plan and the skill explain what to do |
| 13 | Low | Unknown error codes counted as clear refusals; one look decided that all is gone; keys of a removed user were not looked for; one delay was counted with another | Fixed |
| 14 | Low | Some documents were outdated or silent about the secrets left after `kill -9` | Corrected |

These fixes were checked only by their author: all 849 tests passed, and each of 57 removed safeguards made a test fail. The three tests were stopped once at each of 117 points; 112 ended clean, and 5 left one empty bucket without a marker, the [known case](../decisions/ADR-0007-bucket-ownership-marker.md). The tool made and removed everything again on the local AIStor server, also after `kill -9`.

A nineteenth review, by another separate Claude agent, covered `a8f79b9` (the fixes above). It found 11 of the 14 fixed, and 1, 4 and 13 only partly, so the table above claims too much for these three. It found no way to touch something the tool did not make, no wrong pass and no leaked secret. Verdict: **not on a cluster before A, B and C are fixed and tested, and those changes checked by someone else; after that one confirmed run at a time, `IAM-TEN-012` first**.

| No. | Severity | Finding | Result |
|---|---|---|---|
| A | Medium | The cleanup removes the group first, so a delete that the group's `Deny` had stopped could work for a moment, and was reported as a failure of the product | The test looks whether the tool is still at work before it notes such an answer |
| B | Medium | If the alias led to another cluster while the tool ran, it said "everything is removed" | The deployment ID is checked at the start and the end of each look |
| C | Medium | A key that outlived its user was never noticed by the cleanup | Each key is removed and asked for by its name. The answers were seen on the local AIStor server |
| D | Low | Something that came back again and again held the tool without a limit | It gives up after about twelve minutes |
| E | Low | One refusal of an untouched credential read as if it had stopped | The report says that it worked again later. It is still a failure; the owner may decide otherwise |
| F | Low | Eight more safeguards had no test | Each has one |
| G | Low | The documents did not mention the alias, a check by hand, or what may differ on a cluster | Added |

These changes were checked only by their author: all 862 tests passed, and each of 72 removed safeguards made a test fail. The stop sweep gave the same result as before. The tool again removed everything on the local AIStor server, also after `kill -9` and for keys whose user was gone.

A twentieth review, by a third separate Claude agent, covered only `44d0811`. C, D and E were fixed; A and B only for the cases described; F and G not completely. Verdict: **`IAM-TEN-012` may run once on a dedicated lab cluster, as far as safety goes, after H1 and H2 are fixed and tested and those two changes are checked by someone other than their author**. It also asked for a profile with one cluster, the network block, better instructions, the owner's answer about the `mc` commands that run without that block, and the missing tests. It could not check real `mc`, real error codes or delays between servers. Allowing the run is the owner's decision.

| No. | Severity | Finding | Result |
|---|---|---|---|
| H1 | Medium | After the tool had ended, an unknown answer with status 400 was still reported as a failure of the product | Any request that fails is followed by the question whether the tool still runs. Failures seen earlier stay |
| H2 | Medium | If the alias led to another cluster for a while, a step could make the user there, and the tool later said "everything is removed" | The deployment ID is checked before each step. A change between the check and the end of the step is still not noticed |
| H3 | Low | Three safeguards had no test | Each has one |
| H4 | Low | The instructions did not say that the look by hand runs without the network block, what it cannot show, and when to reconcile | Added |
| H5 | Low | With a very small `--late-seconds` the tool gives up too early and says that something may be left | Only the help text says to keep the default. The alarm is false but safe |

The reviewer's full run had 2 failures in 862 tests, `test_revoked_logins` and `test_a_wide_login_that_works_nowhere`. Each passed four times alone; a busy machine is the likely cause, not a proven one.

After these fixes, checked only by their author: all 867 tests passed, each of 78 removed or weakened safeguards made a test fail, the stop sweep gave the same result as before, and the tool removed everything on the local AIStor server.

The same reviewer then checked `1402bd7`, which it had not written. **H1 and H2 are fixed; as far as safety goes, `IAM-TEN-012` may run once on a dedicated lab cluster**, with a one-cluster profile, the network block, the default times, a confirmation for exactly this run, and nobody changing the `mc` alias or any users meanwhile. All 98 tests of `test_changes` passed; it did not repeat the full suite. Its three low findings changed only documents and one test: the first step's gap is longer than "an instant", small gaps in the instructions, and codes that were not tested for the wrong question. One slow answer to the new check ends the run as `INCONCLUSIVE`, which is safe.
