# ADR-0009: Change users, groups and policies through a separate tool

- **Status:** Proposed. The owner agreed on 2026-12-29 to build it with this design; accepting it, and each run on a cluster, are separate decisions
- **Date:** 2026-12-29

## Context

The tests of [withdrawn permissions](../testing/tenant-credentials-plan.md#part-b-the-safety-design) need an administrator. That right cannot be narrowed to certain users, so the protection must come from what our program can ask for.

## Decision

1. The framework never gets an administrator credential. `tools/identity_changes.py` uses the operator's own `mc` login and runs as a second program.
2. A test asks for a step by its name from a fixed list. It cannot send a user name, a policy or a command. An unknown step ends the tool.
3. Every name comes from ten random digits (40 bits) that the tool chooses: user and group `avf-chg-<digits>`, policies `avf-chg-<digits>-full` and `-no-delete`, keys `avf-chg-<digits>` plus two digits. The tool never touches another name. If one is taken, nothing is made.
4. A policy can have one of three fixed texts. They cover only buckets named `avf-chg-<digits>-*` and contain no `admin:` permission.
5. The digits and the cluster's deployment ID are saved in a private record before the first create. The names are the only proof of ownership, because AIStor users and groups carry no marker of ours.
6. The tool removes everything when the test asks, after its time limit, when a step fails, and when it is stopped. It then asks for the user, the group, each policy and each key again, by name, after checking that the `mc` alias still leads to the same cluster. Only the cluster's own "there is no such" counts as gone, twice in a row, because one server may know less than another. After any answer that is not on a short list of clear refusals it keeps looking for three more minutes. After about twelve minutes without success it gives up, keeps the record and says so.
7. After `kill -9` or a crash, `--finish` removes what the record names, and only on the cluster with the recorded deployment ID. Until then the tool refuses a new start for that cluster.
8. It says that it ends **before** it removes anything. The test looks for that after each round of requests and only then notes the refusals, and it looks again when a request ends the test with an error, so the tool's cleanup can never pass for a withdrawn permission, or for a fault of the product.
9. Secrets go to `mc` as input and to the test through a private directory in memory, which the tool empties at the end.
10. Before anything else, and again before each step, the cluster's deployment ID must be the one in the profile, so that nothing is made on another cluster if the `mc` alias changes. A change between the check and the end of the step is not noticed. For the first step that is seconds, or minutes if `mc` is slow, because it first looks whether all names are free. So the alias must not change while the tool runs. Also, the profile must be attested as `DISPOSABLE`. The test compares that ID with the cluster it is connected to.

## Consequences

- After a crash an enabled user stays until someone runs `--finish`. It can reach only the test bucket of its run. Its access keys end after two hours, even if they outlive the user; the user itself does not end. After `kill -9` its secret also stays in the directory in memory, until the operator deletes that directory or the host restarts. The host may write memory to a swap area on disk.
- If only the test is killed, the tool ends by itself when no request comes for 30 minutes.
- If someone else joins the test group, AIStor refuses to remove it. The tool then ends with code 3 and leaves the group, the user and the policies for the operator.
- Lists of users, groups and policies are compared before and after, only by name for groups and policies. A change to the text of someone else's policy is not noticed. If the lists differ or cannot be compared, the test is `INCONCLUSIVE`, because the tool cannot tell who changed them. A failure found earlier stays a failure.
- It does not protect against a malicious program that runs as root on the runner host.

## Evidence

The tool made every change and removed everything, also after `kill -9`, against one local AIStor server (`2026-08-07T18-34-35Z`, no license, no network) with the installed `mc`. That server refuses all S3 requests, so the tests themselves have run only against the local stand-in. There is no evidence from a cluster.
