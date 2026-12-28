# Core S3 plan: the next tests

**Status:** the owner agreed to this order on 2026-12-26. Batches A and B are built and [reviewed](../reviews/phase-1b-safety-self-review.md). Batch [A](#result-of-batch-a) and batch [B](#result-of-batch-b) passed once on `cl1miniossl`. Batch [C](#batch-c-edge-cases) is built and ran twice on `cl1miniossl` with the same result: five of its seven tests passed, and two showed [differences from AWS](#result-of-the-third-combined-run). It was [reviewed](../reviews/phase-1b-safety-self-review.md) before the first run, but the fixes made after that review were then checked only by their author. The ninth review has since approved them. Another run needs the owner's request.

## Goal

Show which everyday S3 operations work on AIStor, which do not, and where they differ from AWS documentation. The [qualification plan](qualification-plan.md) puts tenancy before core S3. The owner agreed to do core S3 first, because it needs only the existing limited credential plus a few permissions, not an administrator credential. Tenancy and policies come straight after.

## Before the first new cluster run

1. *Done at `dc52f2c`.* An independent review of the changes in `00323bc` and later (condition of closing [Phase 1B](phase-1b-entry-plan.md#exit-criteria)). The fixes that followed were checked only by their author.
2. *Done.* The scenarios are in `scenarios.py`, separate from the engine.
3. *Done.* [`run-all`](../guides/operator-guide.md#run-every-test-with-one-summary-page) runs every allowed test, each as its own run, and writes one summary page. First used on a cluster on 2026-12-26: [result](#result-of-the-first-combined-run).
4. *Done for batch A.* Each check names the AWS page it is compared with ([ADR-0005](../decisions/ADR-0005-aws-parity-model.md)).
5. *Done on `cl1miniossl`.* The policy of the runner's user also allows `s3:GetBucketPolicy`, `s3:GetObjectTagging`, `s3:PutObjectTagging` and `s3:DeleteObjectTagging`.

## Baseline of 28 December 2026

All 26 tests ran again on both clusters (`cl1-all-7`, `cl2-all-2`), one cluster after the other, because the framework's code had changed. Framework version `0.1.0+650393328892` (unchanged from commit `7461927` on), AIStor release `2026-09-19T17:05:25Z`, inside the network block. **On each cluster 24 passed, and `S3-OBJ-007` and `S3-MPU-006` showed exactly the known differences.** Every cleanup is `SUCCEEDED`.

These runs are the "before" side for the next upgrade until 4 January 2027, if the runs after it use the same profiles and the same framework code. The code has changed since; the owner plans the upgrade for later, so the baseline is repeated just before it. The [replication tests](bucket-replication-plan.md#result-of-step-1) are not part of them.

| Test | Checks passed on each | Manifest SHA-256 on `cl1miniossl` | Manifest SHA-256 on `cl2miniossl` |
|---|---|---|---|
| `S3-BKT-PROBE-002` | 3 of 3 | `77f10878f1f1d0235623d6294df779c86c555cee3e4c05cadb3f7b30220fdf2c` | `cc935c8dfab08588be59dea60605fa3edfa3a7a25f27e278c9a6fedbcfed2077` |
| `S3-OBJ-CRUD-001` | 5 of 5 | `bd046392878890a4f5b5cc3b849101d0c97d93bd1e7a8c1c4b3bd44274c8bff4` | `d08129eee40643ae77ea003ee62374e6dc8ac9a9b59bdadd5ed77517ebe83be7` |
| `S3-MPU-002` | 4 of 4 | `88557a1bafce1ad89e9aefb81e4ea81950d4d85dfe5c70e89efbd60f3ab2b738` | `e5703641be4e572c562835cc68785e9a5ea43c1f0a33164f36b3e8cf0967dec0` |
| `S3-OBJ-002` | 4 of 4 | `75d67847a55a2b90f90ffa78b6a765f0444ddb4995ed423c0221e90fa86d9c27` | `d51aa99ed1966814da176ef20f2f95da9bb773740b26ef511bc0a5ecda72dc4e` |
| `S3-OBJ-006` | 9 of 9 | `88513617ce9836875f716c4edf359d1202b7d1d7b10c2af8187476fea8e1d47a` | `625ecf81e67c26d48381df85dffd73e072a6856856c4ed95eed5af3ca04ef8a5` |
| `S3-OBJ-004` | 7 of 7 | `11e5abadbc112f729a725c7aebbc3a6da048e6e752ebd468b3a1e15433526a17` | `fed3116dac11409782d5303b311c5262b5e9eeb36dc61e51e403705b5505fa1d` |
| `S3-OBJ-008` | 8 of 8 | `25474dc1c62f596e3524f6ec3929183e6d5dfe2775333e5a0fe27617545ebd57` | `8772494fa3b38623d6e6786afc78396e226090028d6ed34503bb8faf744a0f0a` |
| `S3-OBJ-010` | 3 of 3 | `6229696630a42e94fc62e92ff003fa45e019c90e761e2a6422217b307f157ba7` | `6742e1ee0ad6a2006d340c5e757df35f5a3160a6339becc659bcac9891a41eea` |
| `S3-MPU-001` | 4 of 4 | `fe5c58ed658b63d56ee4397f64def24453f30e4c6f8282453b7accd48a8b3c6e` | `845bd8eaa0f4d6a5c66fb381a357ecc1017b5201f1318a8ba54186a79e1f818c` |
| `S3-MPU-003` | 2 of 2 | `f462c9e5bc2f910f6cb3ecef92dc20cbb16402e04e4bb8cf109ce65d0403694c` | `b39f5e81ba8e0e2592b65e5e4a8b361b3e03410e92da1336d850333f77dee16c` |
| `S3-MPU-005` | 4 of 4 | `07507046101fb03844164d1526e7a224f9fdf4270100e5f55b3f46a528edfb94` | `264ea086355037c7e5a2b97ff6c42170a959de2296318140e43e4544a79f1fce` |
| `S3-OBJ-005` | 3 of 3 | `cb8798611dabc9cf2b5516c390db4fd7b875d2a56c61f522f1df1176f17e6db9` | `a9e6736331ec8331cef8c0a4a96ac870375c2c31ebca03202515e3d04374e14f` |
| `S3-OBJ-007` | 3 of 4 | `da0cc4eadb843a6df5ef58dcf56e122fb27a1fa624eec54897166e8e1e65542f` | `ee4adb14ff8838274f54252270d0d4d3c8903ee13338ee00f24a5e5861bf2969` |
| `S3-OBJ-009` | 5 of 5 | `1cab86d389d58865eb2831659e83d4177901d04d6e739dc3ce92afcbd577aa5d` | `c161768b7f1bee72ba344ff62ea1c157092c3d4ad13cd75dafdafdbb668dd61d` |
| `S3-OBJ-011` | 4 of 4 | `930bc39b7343f1850b3931eb11131aff1d37b9ad185dd98f35e8c476ff79574e` | `236d7404f260bc0c56f6e92a84b762ff1ac359969495e6de2aebd730f98f569b` |
| `S3-OBJ-012` | 7 of 7 | `e11daf4fa6c2aba51fb2952e16420fb54f3aaf5837279358ef6786f04c5d5508` | `b324ffa4944405b504876ca6d98ab4c7c83700a9e267d2f5d03a48b19d1c1865` |
| `S3-MPU-004` | 3 of 3 | `091247d446654e7523da704aae961aa89ca2bbe21ef13e31bcd4aa901535fa9c` | `a5a42ba4c5896213d9b9bdadd4ceb2351bd9716c46d36782358e2ec918fd00c4` |
| `S3-MPU-006` | 1 of 4 | `2932753190909d8bd597a03263938cfa172a1a8a5f9183fa7165af50cffc9cba` | `7405482d1908fad5ed23f3054f8841b78a9d012b2d9e2a21f2ac67b00b11174b` |
| `S3-VSN-001` | 9 of 9 | `21e269e8f958bd084e627b2607d3de1ba46afbe01458c2b81dbed59ad31a60f7` | `7c3b2a2e6ad1d9dda85365c680091cc6c667f36d8a063dc156a2c8ca6f1967e4` |
| `S3-VSN-002` | 10 of 10 | `08169e679bc4272f1594fb90835fcf55a186d29027bb503d78b0330cbf04e50f` | `3fdb8dfd6701483890d87fd5b05190571a60c2ea67596ed5b947587a0a91f788` |
| `S3-VSN-003` | 6 of 6 | `d301dca633309da8ab48846d76c8a374667766a60b1142a6bc46c86020d605a4` | `014a657a148a634a77eb769fab1ddc88281d4a6907db006ff740c1d3517241fd` |
| `IAM-TEN-002` | 2 of 2 | `acf879992cfb04c35ca62b82c41309e2b47425291efcff7cd7c52faee22139b1` | `dd44a69687298738f964519d97ccdac0165a9cbdeade2dabb65a57820c45b412` |
| `IAM-TEN-003` | 6 of 6 | `63c99e7413562d578962c2c50c0e9311eb591dd5af3dcd2cf66baad6edce2008` | `ad07f69733a964ad67e721ddad2fe5d8245224c0d3f7b3357ccf4c5e6cd0e28b` |
| `IAM-TEN-004` | 4 of 4 | `fc009345c25156553ececa90af6458089c7de577e682e906ac585d31bff48e26` | `a294f6b723b160f971bbf87c70fedfa597cf2d4843b548f7356db848dd97bff1` |
| `IAM-TEN-005` | 6 of 6 | `813960d56b7afe0e2e26bb64c07458b07cf98a58c22cb077ec8e4b8df5dd0609` | `86bdda18a61e8e8053a8db547dc2a2b1193fdc4bdaf63ac68a9275ce1b78d2e9` |
| `IAM-TEN-009` | 6 of 6 | `7ce04335ebe17cd5234e3b8257e4c41903d728cd4da27586b7940785f8d4b5ce` | `36719102c22ad0acb0d65b6eb2f1a38c8b81bd49283aaec11cd4965a59bc8473` |

## Result on the second cluster

All 26 tests ran on `cl2miniossl` for the first time on 2026-12-28 (`cl2-all-1`, framework commit `2be9f8b`, version `0.1.0+f6dfac3c4304`), AIStor release `2026-09-19T17:05:25Z`, inside the [network block](../guides/operator-guide.md#block-all-other-network-traffic). **24 passed. `S3-OBJ-007` and `S3-MPU-006` failed with exactly the same answers as in the [sixth run](#result-of-the-sixth-combined-run) on `cl1miniossl`**, which are the [known differences](../operations/upgrade-regression.md#known-differences). Everything created was deleted, and each deletion was confirmed. Afterwards the cluster listed the same four other buckets as before.

The [baseline of 28 December](#baseline-of-28-december-2026) replaces this run for release comparisons.

| Test | Checks passed | Compared with AWS documentation | Cleanup | Manifest SHA-256 |
|---|---|---|---|---|
| `S3-BKT-PROBE-002` | 3 of 3 | `UNKNOWN` | `SUCCEEDED` | `a3ba65da31c5847f2a53cd90bc72103826dbbd4f90e6cd3bde1c02289738cea2` |
| `S3-OBJ-CRUD-001` | 5 of 5 | `UNKNOWN` | `SUCCEEDED` | `0a4789e9a6ed053bbb3c44184feb246b9c0c3137dd4733a672e86c479cbe3135` |
| `S3-MPU-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `a66b7b47be634407b9471825eae88ea50579e7be58ae593eb63565a96bf7fc03` |
| `S3-OBJ-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `c42f8f06a8849c995a3e656019f06cf4ad05323c02eea7af2ea6e4762c676a96` |
| `S3-OBJ-006` | 9 of 9 | `SAME` | `SUCCEEDED` | `daa89c84837f9af161f1d828b98dd96735d9ec1540007b064295d4a8f5df1235` |
| `S3-OBJ-004` | 7 of 7 | `SAME` | `SUCCEEDED` | `a064403eddc6a60f1928e74fec50843839ad2a0564d44f76f8c9fe7484d48cbc` |
| `S3-OBJ-008` | 8 of 8 | `SAME` | `SUCCEEDED` | `846acc26ecd2789efbb1ede257538437b4d75dab5411295d8498cf0d792768ed` |
| `S3-OBJ-010` | 3 of 3 | `SAME` | `SUCCEEDED` | `a0b7ae6e254b78071a2a74377d40df74c6cf0fc474deaea8fead437f67b8f28e` |
| `S3-MPU-001` | 4 of 4 | `SAME` | `SUCCEEDED` | `8fcc314005017c77620ff9ffc39bdd7dbf15bbfdcb44c86b81cfed2d85c73c05` |
| `S3-MPU-003` | 2 of 2 | `SAME` | `SUCCEEDED` | `86aef4f5bb9d117f32c6729fc0db306941d3d009b95222baacae7f5cc1c76ec0` |
| `S3-MPU-005` | 4 of 4 | `SAME` | `SUCCEEDED` | `2e5c442725ee71205c00c248dbe572ae5d2b9495ee9049b95bd64ffe82628e34` |
| `S3-OBJ-005` | 3 of 3 | `SAME` | `SUCCEEDED` | `5f9f202d4a2be9fb1533977e7cd9eeca04f821bad07b34f4cb3e58aca45120ec` |
| `S3-OBJ-007` | 3 of 4 | `DIFFERENT` | `SUCCEEDED` | `8edcae82d467432a5c1ec1bba878ee54cfef60256ff56fa2c19d04a87e4a65d8` |
| `S3-OBJ-009` | 5 of 5 | `SAME` | `SUCCEEDED` | `86e57d601ad6b9d25c48d44b5698c2a94e856cc5b83c7c980f13e23b8ed5773d` |
| `S3-OBJ-011` | 4 of 4 | `SAME` | `SUCCEEDED` | `053e375f04e1e99b51b0893e9276fee39f989dbb02d25bf239cb6286d59c6240` |
| `S3-OBJ-012` | 7 of 7 | `UNKNOWN` | `SUCCEEDED` | `7bada32ee0e7d008a9c3ab171d712a7ee234b388d2ec6f604fa5548750f2e6f1` |
| `S3-MPU-004` | 3 of 3 | `SAME` | `SUCCEEDED` | `1db1eade468430c2ee8cb98c62b8ba4dbd518e066cd3fcffecc9ba535c25af75` |
| `S3-MPU-006` | 1 of 4 | `DIFFERENT` | `SUCCEEDED` | `f5490fdac1409c0d878a545594679d8f5b255ac88c17ed6d2bf29b3052e2cc8d` |
| `S3-VSN-001` | 9 of 9 | `SAME` | `SUCCEEDED` | `2210ebac18f33e17de773708c81da332e088d33bb55a3dc0cb9136c5035f533e` |
| `S3-VSN-002` | 10 of 10 | `SAME` | `SUCCEEDED` | `cfe8d05b66a9290e011dda4234620bbb7bf42c65aa4c5476df5dfa933aeddcef` |
| `S3-VSN-003` | 6 of 6 | `SAME` | `SUCCEEDED` | `2697d6ebe5aa8f123fcaf2656057c2d7e383fd9ba7ee88b2de929af8102cbf4c` |
| `IAM-TEN-002` | 2 of 2 | `UNKNOWN` | `SUCCEEDED` | `cd4389dfb1d78194ded999cef38868a7119078d3c447100e8cdd033d5c7d7ce9` |
| `IAM-TEN-003` | 6 of 6 | `UNKNOWN` | `SUCCEEDED` | `1ddeb23b10c7d720bfc1dd2ad8444ee6b01057c2adc03f88bbed0254e06a7de0` |
| `IAM-TEN-004` | 4 of 4 | `UNKNOWN` | `SUCCEEDED` | `5f4605cbd3fd357f00808f9e682b2be795936c50bd6c0708efc8530fdb2676d5` |
| `IAM-TEN-005` | 6 of 6 | `UNKNOWN` | `SUCCEEDED` | `34fe10bd738dd65c272c27acfde123060fa754df3d11b25c252eed676a77dd3c` |
| `IAM-TEN-009` | 6 of 6 | `UNKNOWN` | `SUCCEEDED` | `fd5f5c1e7899f93c3931df42e92ce5e1105cc1fb4a0d469d40aec262b858baee` |

## Result of the sixth combined run

All 26 tests, now with the three versioning tests `S3-VSN-001` to `S3-VSN-003`, ran on `cl1miniossl` on 2026-12-27 (`cl1-all-6`, framework commit `ee8305a`, version `0.1.0+d7124ce4f766`), AIStor release `2026-09-19T17:05:25Z`, inside the [network block](../guides/operator-guide.md#block-all-other-network-traffic). **24 passed. `S3-OBJ-007` and `S3-MPU-006` failed only in the ways listed as [known differences](../operations/upgrade-regression.md#known-differences).** Everything created was deleted, and each deletion was confirmed.

The versioning tests cover one small file and at most three versions, once. They leave out paused versioning, versions of tags, copies, uploads in parts and long lists.

This run can be the "before" side of a release comparison until 3 January 2027, if the run after the upgrade uses the same profile and the same framework code. The code has changed since, so check out `ee8305a` for that run, or make a new "before" run first.

| Test | Checks passed | Compared with AWS documentation | Cleanup | Manifest SHA-256 |
|---|---|---|---|---|
| `S3-BKT-PROBE-002` | 3 of 3 | `UNKNOWN` | `SUCCEEDED` | `f4a68c2b598780897f3104b5ff86a64b206792ce24d8fabf9ac3919656d37d2f` |
| `S3-OBJ-CRUD-001` | 5 of 5 | `UNKNOWN` | `SUCCEEDED` | `fb9b597c175e2dfdb176921ceb29de3fb045f1834692537e1a4ea2be722883ab` |
| `S3-MPU-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `a51a3e426a856dfb33b0f5a4c4eae8411eed63a5128acbf2e2a0463163a13f25` |
| `S3-OBJ-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `f532be784e400577955866fd35a2d5c166a7b04f8007a5228a8cd40935377c94` |
| `S3-OBJ-006` | 9 of 9 | `SAME` | `SUCCEEDED` | `acbfaeac12a2c54b55aa4f3e47aa23bce7689b84ef20eb39cf58745d8d3fda94` |
| `S3-OBJ-004` | 7 of 7 | `SAME` | `SUCCEEDED` | `a64eb0bd32530b153bdaf1bca4204a1bab7b13a32ff688e7b85db7fae558c7e5` |
| `S3-OBJ-008` | 8 of 8 | `SAME` | `SUCCEEDED` | `7ae8aecfeeb1e61fb6a260c9dddb8eac58e3d470882ae30f6a15109f7253288f` |
| `S3-OBJ-010` | 3 of 3 | `SAME` | `SUCCEEDED` | `508fda5d2c8ed4c19d91646c888ed019aa4c52c30447a477cca0e4f31f1dc56b` |
| `S3-MPU-001` | 4 of 4 | `SAME` | `SUCCEEDED` | `e3cd27d95bad3092fa24926d2078c966213f1d63ce8adbdbedb30b9a6ef60366` |
| `S3-MPU-003` | 2 of 2 | `SAME` | `SUCCEEDED` | `0a9b25c68e7435e66970de712522a2c1ac44dc760146ed215a9cb1e9aba694b9` |
| `S3-MPU-005` | 4 of 4 | `SAME` | `SUCCEEDED` | `8b084932e67f6af8e333cd99b4f36b8a19b4399978b4dd8e56097ddf1c69967d` |
| `S3-OBJ-005` | 3 of 3 | `SAME` | `SUCCEEDED` | `5fd87535481dd6c9b618f020991786e6980f86665aaecd1bde7d0bc60131f749` |
| `S3-OBJ-007` | 3 of 4 | `DIFFERENT` | `SUCCEEDED` | `f1e166fb9b86fc89e5776e29b913b0ced1cdd0d0fb537dd05b2fa3770dccb3f2` |
| `S3-OBJ-009` | 5 of 5 | `SAME` | `SUCCEEDED` | `d4a8871e80c0a4919cda5629cfa2b7b79e7ddf1b0adb67d6dc47aa53c244fbe8` |
| `S3-OBJ-011` | 4 of 4 | `SAME` | `SUCCEEDED` | `d04f24fddff55089de1d6a7f43418b3d3c80efbe7a801974e27ef20d0557a236` |
| `S3-OBJ-012` | 7 of 7 | `UNKNOWN` | `SUCCEEDED` | `19f73f286cb7d1783aa3ed9cad4e3f5724c4f42a9a6c15665b1fe577b2150cb7` |
| `S3-MPU-004` | 3 of 3 | `SAME` | `SUCCEEDED` | `38a87ff21cd589e53b2c228ba081717b6f8b5954b29aececc1a5434e9d81192c` |
| `S3-MPU-006` | 1 of 4 | `DIFFERENT` | `SUCCEEDED` | `ebecffdec7b46ca28ac4553f59289884a27025241941653048aca426c3ceb422` |
| `S3-VSN-001` | 9 of 9 | `SAME` | `SUCCEEDED` | `4e89e19340dc24d4d523f4b495cba442a6c177f62dd6a1499e9997f9fa54b855` |
| `S3-VSN-002` | 10 of 10 | `SAME` | `SUCCEEDED` | `0284a4b83c6ae3faad29c1d18ab858c3c3973f9e725db376fe88241f8af8f967` |
| `S3-VSN-003` | 6 of 6 | `SAME` | `SUCCEEDED` | `52d034c5920a153d3488f68cb9930a23b9e193c64942a3292c373d62964881e0` |
| `IAM-TEN-002` | 2 of 2 | `UNKNOWN` | `SUCCEEDED` | `73edde5469362fcb8781370994cc79551fefa752d15adf9f2be391e66b12d8a8` |
| `IAM-TEN-003` | 6 of 6 | `UNKNOWN` | `SUCCEEDED` | `8474e1724238271c60b9f4ab1a2d4c106907046e81902ca1601be76f38697825` |
| `IAM-TEN-004` | 4 of 4 | `UNKNOWN` | `SUCCEEDED` | `f536557744521b9f3faae2078e78122cfaef9250f68705c2e13ad65d2994a6d2` |
| `IAM-TEN-005` | 6 of 6 | `UNKNOWN` | `SUCCEEDED` | `f9137d98f7083a08cd6dfe974cf1d3ecafee316b0735d61caa5805dae2672ad0` |
| `IAM-TEN-009` | 6 of 6 | `UNKNOWN` | `SUCCEEDED` | `dc9e453d167130de1856fec5e82134863379c16476bcd7f4db6dfe24770e85d2` |

The packages were exported and verified, and are deleted by 3 January 2027.

## Result of the fifth combined run

All 23 tests, now with the five [tenant isolation tests](tenant-isolation-plan.md#result), ran on `cl1miniossl` on 2026-12-27 (`cl1-all-5`, framework commit `7d6a19e`, version `0.1.0+f07e7e173e80`), AIStor release `2026-09-19T17:05:25Z`, inside the [network block](../guides/operator-guide.md#block-all-other-network-traffic). **21 passed. `S3-OBJ-007` and `S3-MPU-006` failed only in the ways listed as [known differences](../operations/upgrade-regression.md#known-differences).** Everything created was deleted, and each deletion was confirmed.

The framework code has changed since, so this run can no longer be the "before" side of a release comparison; the sixth run can.

| Test | Checks passed | Compared with AWS documentation | Cleanup | Manifest SHA-256 |
|---|---|---|---|---|
| `S3-BKT-PROBE-002` | 3 of 3 | `UNKNOWN` | `SUCCEEDED` | `ae1d27b5cb9a1ad39537a5ead9ffc828a71495716bfd404ceda1278853b38ee7` |
| `S3-OBJ-CRUD-001` | 5 of 5 | `UNKNOWN` | `SUCCEEDED` | `edcab71dee627c8dd34434e64c6299b194b29de8ee3825ec432646aa135e65fa` |
| `S3-MPU-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `7e1bc244371d9045369b78f103a6169a280a65a96060854e0e188056d44ef451` |
| `S3-OBJ-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `2b0937f278b24d1676b318ac455b9822f202cd43cc77ba48bd210a63bac0cd44` |
| `S3-OBJ-006` | 9 of 9 | `SAME` | `SUCCEEDED` | `57735fd65ab8d2c978d9b7715d63d75ee822529fd8eb3561b6cb3b49d5ea3ad7` |
| `S3-OBJ-004` | 7 of 7 | `SAME` | `SUCCEEDED` | `7a7ab44121e0c2f99add0ab4e20458bda0e38d7d3c663deeec58ab4c1e1725df` |
| `S3-OBJ-008` | 8 of 8 | `SAME` | `SUCCEEDED` | `3a33207b0996682a6370a37140b3bd3eca34c5e1e96acd6f82afe82d9a16a6b8` |
| `S3-OBJ-010` | 3 of 3 | `SAME` | `SUCCEEDED` | `f0cf27585345d617c9fbb023d6d4efa7b9d0fdd565a7315974e26c5474809a57` |
| `S3-MPU-001` | 4 of 4 | `SAME` | `SUCCEEDED` | `575f0affd034a1a54a175e555e88ffdb8122935cd8b5fa7dc3e68f452675a91a` |
| `S3-MPU-003` | 2 of 2 | `SAME` | `SUCCEEDED` | `f9435cf446b5283971fc5841b4a0e8e3b0b84f750950a44e8c1258e16caa8f1f` |
| `S3-MPU-005` | 4 of 4 | `SAME` | `SUCCEEDED` | `590936262564a8fbd0fa162a48afead23017f0d25d2d7a462d969d076500267c` |
| `S3-OBJ-005` | 3 of 3 | `SAME` | `SUCCEEDED` | `b0935d7eec3573b7f6bd4375b48c5eaae312017813e5a4faaab79f94e8a6cde0` |
| `S3-OBJ-007` | 3 of 4 | `DIFFERENT` | `SUCCEEDED` | `474facc200b81a2bd324aff15b3462325f4992e91dab91e022a9a7f04e1f940b` |
| `S3-OBJ-009` | 5 of 5 | `SAME` | `SUCCEEDED` | `acbed75d40af03394e84853d8f964477b9a0056544c68c53b264b19ed23e6e93` |
| `S3-OBJ-011` | 4 of 4 | `SAME` | `SUCCEEDED` | `bfde72b54d94125cd9e204e77e843c69f7616cb14b5002377c9f4629c0f148e3` |
| `S3-OBJ-012` | 7 of 7 | `UNKNOWN` | `SUCCEEDED` | `dc978683c5a23941897c037e8c07b60a48f3f7b6c1404d1cc5de9a61bcd7a0bb` |
| `S3-MPU-004` | 3 of 3 | `SAME` | `SUCCEEDED` | `0dcff5f8730728923d7c0bdb79c31532ba683c6606687bcc09240db9ab04c144` |
| `S3-MPU-006` | 1 of 4 | `DIFFERENT` | `SUCCEEDED` | `37e598ff553d8597a699e5a04395cc73a294d3c0a3b833d1af418d7151890623` |
| `IAM-TEN-002` | 2 of 2 | `UNKNOWN` | `SUCCEEDED` | `8cb3023265d0e94745ac82b447fc6588645e4c0f10076428bac77eb3f4f005bd` |
| `IAM-TEN-003` | 6 of 6 | `UNKNOWN` | `SUCCEEDED` | `fc5821e4102c5b19c22c204fcd57fdc4261b371155c698ccd3fc99353f09b495` |
| `IAM-TEN-004` | 4 of 4 | `UNKNOWN` | `SUCCEEDED` | `a2d848a40322a196fa3b39b340e3fbb6f647ad07b943094fae7909e111536c4f` |
| `IAM-TEN-005` | 6 of 6 | `UNKNOWN` | `SUCCEEDED` | `6c0dd380acc2cc8f73b20850305abb58f4c4b23844795d42518f182affba0cf7` |
| `IAM-TEN-009` | 6 of 6 | `UNKNOWN` | `SUCCEEDED` | `826467f0e23f4872760914384727acad0867a853d7343a724f36a8dc6f01e198` |

The packages were exported and verified, and are deleted by 3 January 2027.

## Result of the fourth combined run

All 18 tests ran again on `cl1miniossl` on 2026-12-27 (`cl1-all-4`, framework commit `c0ca71a`, version `0.1.0+453b3ab72d2e`), same AIStor release, inside the [network block](../guides/operator-guide.md#block-all-other-network-traffic). **16 passed, and `S3-OBJ-007` and `S3-MPU-006` failed exactly as in the third run**, so both count as [known differences](../operations/upgrade-regression.md#known-differences). Everything created was deleted, and each deletion was confirmed.

The framework code and the profile have changed since, so this run can no longer be the "before" side of a release comparison.

| Test | Checks passed | Compared with AWS documentation | Cleanup | Manifest SHA-256 |
|---|---|---|---|---|
| `S3-BKT-PROBE-002` | 3 of 3 | `UNKNOWN` | `SUCCEEDED` | `e7529fbc019654e58918191a6bdbdb7069c4f8399fb8c27f4e8c5f5c541e1bfe` |
| `S3-OBJ-CRUD-001` | 5 of 5 | `UNKNOWN` | `SUCCEEDED` | `8131551c6ca915cfc50c7ac11623a5e2b207a0fa0ce102b9b3aa3bd93bf6b3e4` |
| `S3-MPU-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `9acc6c63c1995cdf5cd3d4795f1c6fac6c095f0a38224e01006cc8cb28d20666` |
| `S3-OBJ-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `ded10de095b1858f25588747bb9c498a5cf5b7be1773f972ffdd3f352418e697` |
| `S3-OBJ-006` | 9 of 9 | `SAME` | `SUCCEEDED` | `bf3284c1e516c232341d572bce63a4eea6b628c0501ed56181d616df4643c325` |
| `S3-OBJ-004` | 7 of 7 | `SAME` | `SUCCEEDED` | `033bcf6ee001f907c0b1cf90522fd98882eb8f13e4a2598fd5e303f8fb1ee5f0` |
| `S3-OBJ-008` | 8 of 8 | `SAME` | `SUCCEEDED` | `06a82ab029b7197e856f0c4391fa82b21877c97fa3b5011f97729d40a625b844` |
| `S3-OBJ-010` | 3 of 3 | `SAME` | `SUCCEEDED` | `30854c2b4154fa6434aec7fdcb3f3167f912648d01d1a306ee94e0ec213d7d63` |
| `S3-MPU-001` | 4 of 4 | `SAME` | `SUCCEEDED` | `8864aee9ae12c0ed2f498e33e78679e1df2287288fdc38a28f495962d80748b2` |
| `S3-MPU-003` | 2 of 2 | `SAME` | `SUCCEEDED` | `6158a7147592b5f4a2747169fc26ba116d2211447bcead0a74af65591fe07a0d` |
| `S3-MPU-005` | 4 of 4 | `SAME` | `SUCCEEDED` | `fb113e737250944b3a18a85bf9d1e8ed122f00ee1ec46fd918e34088a08b4d56` |
| `S3-OBJ-005` | 3 of 3 | `SAME` | `SUCCEEDED` | `6b83fb654aba6feca47f37ff27ecdcd04fd9687b808ed8ff4ac73a3d5de4eddd` |
| `S3-OBJ-007` | 3 of 4 | `DIFFERENT` | `SUCCEEDED` | `28bfa7de37683eab243ac1563843d881b324676e78552b43a459685c1d124fa2` |
| `S3-OBJ-009` | 5 of 5 | `SAME` | `SUCCEEDED` | `832d61eb598e9bfdb33841110e4f860ce816556d97d71f3d55e955b876c6d1ca` |
| `S3-OBJ-011` | 4 of 4 | `SAME` | `SUCCEEDED` | `122b7bd2a321d2aaf0f4b129c73333a8566eedd87849b78f1e0e2bd5c27d1e47` |
| `S3-OBJ-012` | 7 of 7 | `UNKNOWN` | `SUCCEEDED` | `dc941feab02496b98c2bdcb07bbb0e3f21a737ce7ceb8c83d0f0d53b75afd31a` |
| `S3-MPU-004` | 3 of 3 | `SAME` | `SUCCEEDED` | `63f686b7030c35cc7772650abb0114780f368eb87612156f1564ab0ef931b7ac` |
| `S3-MPU-006` | 1 of 4 | `DIFFERENT` | `SUCCEEDED` | `b73999da34614864a137c75711729093ba82c82098a64a73aaf015a64725a525` |

The packages were exported and verified, and are deleted by 3 January 2027.

## Result of the third combined run

All 18 tests ran on `cl1miniossl` on 2026-12-27 (`cl1-all-3`, framework commit `9b70da8`, version `0.1.0+63d7447523b7`), AIStor release `2026-09-19T17:05:25Z`, inside the [network block](../guides/operator-guide.md#block-all-other-network-traffic). **16 passed and 2 failed.** Everything created was deleted, and each deletion was confirmed. It is the first run of batch C on a cluster. No permission was missing.

Both failures are differences from AWS documentation. Each was seen once, on one cluster and release:

| Test | What happened | What MinIO documents (read on 2026-12-27) |
|---|---|---|
| `S3-OBJ-007` | A name with a double slash (`folder//file.txt`) was refused: HTTP 400, `XMinioInvalidObjectName`. The other 12 names and the empty file worked | By default AIStor [rejects names that may cause filesystem conflicts](https://docs.min.io/aistor/reference/aistor-server/extended-name-mode/). The page does not name the double slash for this mode. The *extended* mode has an encoding for it, but can only be chosen at the first start of a cluster |
| `S3-MPU-006` | Searching unfinished uploads by the start of a name returned an empty list with HTTP 200, not an error. A bucket-wide listing found both uploads, but not in name order, and ignored the page size of 1 | [The exact object name is needed as prefix](https://docs.min.io/aistor/developers/s3-api-compatibility/). The order and the page size are not mentioned |

An application that looks for leftovers by folder will therefore find none and get no warning.

| Test | Checks passed | Compared with AWS documentation | Cleanup | Manifest SHA-256 |
|---|---|---|---|---|
| `S3-BKT-PROBE-002` | 3 of 3 | `UNKNOWN` | `SUCCEEDED` | `fe3e5e291edea861cc8d44b2fabb49d942d6410cdae963dc3f1c1fea97fadf1a` |
| `S3-OBJ-CRUD-001` | 5 of 5 | `UNKNOWN` | `SUCCEEDED` | `d71c3505efbea4878e162548fe817abe54f35dc1c09c9c13f3d54eeb9fe64613` |
| `S3-MPU-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `ef42cae4d0c5c81c199838119daf56f00ca5ea173af0c8a4af90cb47c9934c7e` |
| `S3-OBJ-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `75d4980300ffbea743eed61bbbbaa2d29b4c311cd489db7a03892841d463cab6` |
| `S3-OBJ-006` | 9 of 9 | `SAME` | `SUCCEEDED` | `2dc141df450035bc05b5c36df5bb3d7daa9af9189f684e38b50bd3254cfd046f` |
| `S3-OBJ-004` | 7 of 7 | `SAME` | `SUCCEEDED` | `1b6b5bb37f6172581d6c775afaf5b54460d0036a97dd89443c7845bcb39c4203` |
| `S3-OBJ-008` | 8 of 8 | `SAME` | `SUCCEEDED` | `267b10b6008ef38035286acbbf52f6f384ed83aa47c84a2604992c963d4696b8` |
| `S3-OBJ-010` | 3 of 3 | `SAME` | `SUCCEEDED` | `1163cab8befb42f10134099f256bfe595702cb445722d5a0d307b0c66bd4f4b4` |
| `S3-MPU-001` | 4 of 4 | `SAME` | `SUCCEEDED` | `72bc9edb0a74be875e7c6f7c8af080534fc88b976413e86f6ad7e8026610141c` |
| `S3-MPU-003` | 2 of 2 | `SAME` | `SUCCEEDED` | `3302169ec84352680c230f1f87450beec232c27ab133e1130fd2506ebf65b6bb` |
| `S3-MPU-005` | 4 of 4 | `SAME` | `SUCCEEDED` | `899e8b9184622faa9bab03a0241e6caef5e6e32b674ea41b6e9379a95ff13189` |
| `S3-OBJ-005` | 3 of 3 | `SAME` | `SUCCEEDED` | `35807bdf11077317ef3e8358ee0437f4bb9ad7d646e4e30190882503f1814da3` |
| `S3-OBJ-007` | 3 of 4 | `DIFFERENT` | `SUCCEEDED` | `64e97c72d6cd1d845cfd473ac008ea44d4c838bd8e295fbb8fa811a643121ee3` |
| `S3-OBJ-009` | 5 of 5 | `SAME` | `SUCCEEDED` | `fa18296edaab21e790b84079f53b961af774dbb12af7d60f5e11e888e98ce8fc` |
| `S3-OBJ-011` | 4 of 4 | `SAME` | `SUCCEEDED` | `9637c8e42c6d1ec32812279e1ac3ffcb5d88133f0d7a909ac13e1cd6c75e14eb` |
| `S3-OBJ-012` | 7 of 7 | `UNKNOWN` | `SUCCEEDED` | `69973cf0ca97c7da4d8f5d284d7443303bbd5f4cbc9983b2a3b918a42a2a2908` |
| `S3-MPU-004` | 3 of 3 | `SAME` | `SUCCEEDED` | `c9b01c8c8b0046a541ab40bf398cc3b6938910851eb7ec1a092baa39dbcd3188` |
| `S3-MPU-006` | 1 of 4 | `DIFFERENT` | `SUCCEEDED` | `2c93a1a15060e938ed596b216b27b2230186ef3ab84f5ab8d12da5fbd1b40029` |

The packages were exported and verified, and are deleted by 3 January 2027.

## Result of the second combined run

All 11 tests passed again on `cl1miniossl` on 2026-12-26 (`cl1-all-2`, framework commit `fdbe89d`, version `0.1.0+2f473bca3900`), AIStor release `2026-09-19T17:05:25Z`, after the fixes of the seventh review. Nothing was left behind. It ran inside the [network block](../guides/operator-guide.md#block-all-other-network-traffic). It is the same release and cluster as before.

| Test | Checks passed | Compared with AWS documentation | Cleanup | Manifest SHA-256 |
|---|---|---|---|---|
| `S3-BKT-PROBE-002` | 3 of 3 | `UNKNOWN` | `SUCCEEDED` | `1110d84ccc2cd30c244d0793d3f5566ea18953be834e0c060fac22dfee83c342` |
| `S3-OBJ-CRUD-001` | 5 of 5 | `UNKNOWN` | `SUCCEEDED` | `2dc176bee904280d16882ed121e24e308b8c3f4a75c7dec402c1b9fdfa236485` |
| `S3-MPU-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `417afd19459a53dcb53a7a6fffa21a2c2857d2729b6d17d44ff576e4693c3d87` |
| `S3-OBJ-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `2db9b8c210689b98337920d092b659660b43c622e2e38faf9b79aad0499a6cdc` |
| `S3-OBJ-006` | 9 of 9 | `SAME` | `SUCCEEDED` | `1ec8e5aa82f84bfc044b9499d2f9a1b4915034febd99887ff829ef8f0fe5918c` |
| `S3-OBJ-004` | 7 of 7 | `SAME` | `SUCCEEDED` | `c78fd0ca140c9b6aac4683cb5aa79648825431c8f681c6d8b2a2a04dd2ba3f4d` |
| `S3-OBJ-008` | 8 of 8 | `SAME` | `SUCCEEDED` | `b52b5824d7aa197581a24b96be1ea448d8e5fc74bd855883d91453a7da394b84` |
| `S3-OBJ-010` | 3 of 3 | `SAME` | `SUCCEEDED` | `fa03d76f7ec8a544371e18d8d1fc6597533883a8e9edecccd528285f9d2e0811` |
| `S3-MPU-001` | 4 of 4 | `SAME` | `SUCCEEDED` | `6a042693d93092d6e1d56c31411a6caf467dcd76e169d0e2314929511defd398` |
| `S3-MPU-003` | 2 of 2 | `SAME` | `SUCCEEDED` | `a6302498564ec294f2ed8ef41758f05ad4436aa44a8ccde39e50da14720047d6` |
| `S3-MPU-005` | 4 of 4 | `SAME` | `SUCCEEDED` | `88bd6766d4905253cd9e016af4b9b4b3311d34427c7493bcfccaa0abbbcd5a7d` |

## Result of the first combined run

All 11 allowed tests passed on `cl1miniossl` on 2026-12-26 in one `run-all` (`cl1-all-1`, framework commit `90f19ac`), AIStor release `2026-09-19T17:05:25Z`. Nothing was left behind. It ran inside the [network block](../guides/operator-guide.md#block-all-other-network-traffic). For these tests it is the second pass on the same release, so it says nothing about other releases or clusters.

| Test | Checks passed | Compared with AWS documentation | Cleanup | Manifest SHA-256 |
|---|---|---|---|---|
| `S3-BKT-PROBE-002` | 3 of 3 | `UNKNOWN` | `SUCCEEDED` | `1c7f6365a492b3e315e23b863f9a7c3ea86c73a352dec7e37cf3ba4b357c3564` |
| `S3-OBJ-CRUD-001` | 5 of 5 | `UNKNOWN` | `SUCCEEDED` | `569a462e7bad71cddecb3cd8aa725d99674c3035b8bc08d3143ee3904daedb3d` |
| `S3-MPU-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `8899289b704b5af35468d53888b953f1b75939d0d0f5460cd65534bfa35698a9` |
| `S3-OBJ-002` | 4 of 4 | `SAME` | `SUCCEEDED` | `ad7d52454f230b62264f900366b9ae086d95c229e609de4e3d811f0a6047239e` |
| `S3-OBJ-006` | 9 of 9 | `SAME` | `SUCCEEDED` | `80cfbaf363f28580f1987037ae0a639385acf1d6b83fe175156798219d02f72b` |
| `S3-OBJ-004` | 6 of 6 | `SAME` | `SUCCEEDED` | `d607fb3a2b0e44aa91fcba49263bac000f19b379213ae2d23ec2ce91cd436f2c` |
| `S3-OBJ-008` | 6 of 6 | `SAME` | `SUCCEEDED` | `ee264a9d2c3e4f8e057c9cede29c1e20a080f8145c6ab7fc7ac19b7e0f0379f9` |
| `S3-OBJ-010` | 3 of 3 | `SAME` | `SUCCEEDED` | `fd5f232ddc74667ecbe7605a541d67985f545757422aec0cdc0df49bc1f23620` |
| `S3-MPU-001` | 4 of 4 | `SAME` | `SUCCEEDED` | `96a16091b2590b5e0ef052565ead4e1c17f5d18e8e7964b5240106a4b5e9944b` |
| `S3-MPU-003` | 2 of 2 | `SAME` | `SUCCEEDED` | `e95be30f6f5e68654c4580b450c90077adf701a71599655972a3bbac41259764` |
| `S3-MPU-005` | 4 of 4 | `SAME` | `SUCCEEDED` | `4964e422b8ebcc4da99514c00d445d328c1bb9494bd66810f4abaa02ca276b60` |

The first two are `UNKNOWN` because not every check in them cites an AWS page.

## Result of batch B

All four multipart tests passed on `cl1miniossl` on 2026-12-26, AIStor release `2026-09-19T17:05:25Z`, framework commit `6379465`, with the bucket ownership probe `cl1-probe-2`. Nothing was left behind. Each ran once.

| Run | Test | Checks passed | Compared with AWS documentation | Cleanup | Manifest SHA-256 |
|---|---|---|---|---|---|
| `cl1-mpu-001-1` | `S3-MPU-001` upload a large file in parts | 4 of 4 | `SAME` | `SUCCEEDED` | `a81cc264c8bca77809449326052bce64ca625220748be3867e304891fb60bffa` |
| `cl1-mpu-002-1` | `S3-MPU-002` cancel an upload in parts | 4 of 4 | `SAME` | `SUCCEEDED` | `f86589ddefc6874ae89762e1f24a0947dfaec9c25ea02845cadbb62503cd1db3` |
| `cl1-mpu-003-1` | `S3-MPU-003` replace a part of an upload | 2 of 2 | `SAME` | `SUCCEEDED` | `ca62231278832bea809e579ad0957641837c541a39a9e29f27afe50b0161126d` |
| `cl1-mpu-005-1` | `S3-MPU-005` refuse a wrong completion | 4 of 4 | `SAME` | `SUCCEEDED` | `3c46287bccbe08b32b97af42602895734be1a5dba0d87faef8bc4f132fb86e72` |

The largest file was 5 MiB and 990 bytes, in two parts, sent one after the other. This says nothing about very large files, many or parallel parts, checksums or encryption. "Same" has the same meaning as for [batch A](#result-of-batch-a). The packages were exported and verified, and are deleted by 2 January 2027.

Not seen: whether this release deletes a bucket that still holds an unfinished upload. The framework never tries that.

What was required before the run:

1. *Done at `35851dd`.* An independent review, also of the fixes made after `dc52f2c`. The fixes that followed were checked only by their author.
2. *Done on 2026-12-26.* The owner approves three more permissions for the runner's user: `s3:AbortMultipartUpload`, `s3:ListBucketMultipartUploads` and `s3:ListMultipartUploadParts` ([steps](../operations/runner-credential.md#change-the-policy)).
3. *Done on 2026-12-26.* The owner approves the larger object size and attests the changed profile.
4. *Done on 2026-12-26.* The owner authorizes the run. `S3-MPU-002` goes first: it is the smallest, and it shows whether cancelling is allowed, which cleanup depends on.

The AWS pages read on 2026-12-26 do not state what listing the parts of a cancelled upload returns, or whether an upload can be completed correctly after a refused attempt. Those are not checked.

## Result of batch A

All five tests passed on `cl1miniossl` on 2026-12-26, AIStor release `2026-09-19T17:05:25Z`, framework commit `b327e6e`, with the bucket ownership probe `cl1-probe-2`. Nothing was left behind. Each ran once.

| Run | Test | Checks passed | Compared with AWS documentation | Cleanup | Manifest SHA-256 |
|---|---|---|---|---|---|
| `cl1-obj-002-1` | `S3-OBJ-002` overwrite an object | 4 of 4 | `SAME` | `SUCCEEDED` | `a7ac1b112ac3991900e5d6d097fc7a8f79c5d1563c3122be22177b90ac892f6b` |
| `cl1-obj-006-1` | `S3-OBJ-006` list objects | 9 of 9 | `SAME` | `SUCCEEDED` | `e96460dd566a0d74fc3f1742a6fff18b99755f35ac07cf0ad019ed93fc5f7728` |
| `cl1-obj-004-1` | `S3-OBJ-004` copy an object | 6 of 6 | `SAME` | `SUCCEEDED` | `9c6895728d3c57590cd13e1130e939e5267ec714fe207495989f1ab4324c2aa4` |
| `cl1-obj-008-1` | `S3-OBJ-008` partial and conditional reads | 6 of 6 | `SAME` | `SUCCEEDED` | `f326d3404fe5583e7e181d3afb98ca3c18d16ecb165fc6668b96e07684dab5ab` |
| `cl1-obj-010-1` | `S3-OBJ-010` object tags | 3 of 3 | `SAME` | `SUCCEEDED` | `b4d59d3ac19d28798779cb83bf06c6853a732bd97057b9cec482a10d28823ed4` |

This covers small files in an unversioned bucket, one request at a time. "Same" means only that these checks match the AWS pages they cite. It is not a statement of support by MinIO.

Also seen on this release:

- The limited user can read its own policy through the AccountInfo request, and the report shows it. It matches the policy that was set.
- The new buckets had no bucket policy.
- The permission names in the runner's policy work for object tags and bucket policies.
- Reading the tags of a file without tags answers 200 with an empty list. AWS does not document this case.

The packages were exported and verified, and are deleted by 2 January 2027 like [the earlier ones](phase-1b-entry-plan.md#evidence).

## Order

IDs are from the [scenario catalogue](scenario-catalogue.md).

| Batch | Scenarios | What it answers | New permissions for the runner (AWS names; not confirmed for AIStor) |
|---|---|---|---|
| A. Everyday objects | `S3-OBJ-002` overwrite, `S3-OBJ-006` list, `S3-OBJ-004` copy, `S3-OBJ-008` ranges and conditional reads, `S3-OBJ-010` object tags | Do normal applications work? | `s3:PutObjectTagging`, `s3:GetObjectTagging`, `s3:DeleteObjectTagging` |
| B. Multipart uploads | `S3-MPU-001` basic, `S3-MPU-002` abort, `S3-MPU-003` replace and list parts, `S3-MPU-005` invalid completion | Do large uploads work, and fail safely? | `s3:AbortMultipartUpload`, `s3:ListMultipartUploadParts`, `s3:ListBucketMultipartUploads` |
| C. Edge cases | `S3-OBJ-005` multi-delete, `S3-OBJ-007` unusual names, `S3-OBJ-009` conditional writes, `S3-OBJ-011` checksums, `S3-OBJ-012` presigned URLs, `S3-MPU-004` copy parts, `S3-MPU-006` list uploads | Where does AIStor differ from AWS in detail? | None expected |

`S3-OBJ-001` and `S3-OBJ-003` are largely covered by `S3-OBJ-CRUD-001`; batch A adds what is missing. Bucket policies, CORS and encryption (`S3-BKT-002`, `S3-BKT-003`) belong to the tenancy and KMS stages.

Batch A leaves out what the AWS pages read on 2026-12-26 do not state: copying an object onto itself, the error for a range outside the object, and what happens to tags when an object is overwritten.

## Batch C: edge cases

Built on 2026-12-26 and run once on a cluster on 2026-12-27 ([result](#result-of-the-third-combined-run)). Expected results come from the AWS pages named in each check, read on 2026-12-26.

| Test | What it answers | Left out |
|---|---|---|
| `S3-OBJ-005` | Does one request delete several files, and only those? | Files that may not be deleted (needs a second policy), large batches |
| `S3-OBJ-007` | Do 13 unusual names and an empty file work? | Names that do not start with `avf-`, control characters, backslash, `.` and `..` |
| `S3-OBJ-009` | Are writes refused if the file exists or has changed? | Two writes at the same moment; conditional copies |
| `S3-OBJ-011` | Is an upload refused if it does not match its checksum? | The error code, which the AWS pages read do not name for this case; algorithms other than SHA-256 and MD5; `GetObjectAttributes`, which needs a new permission |
| `S3-OBJ-012` | Do links work, and only for one file, one kind of request and a limited time? | Policies that restrict links |
| `S3-MPU-004` | Can a file be copied in parts? | Conditions, wrong ranges, other buckets |
| `S3-MPU-006` | Can unfinished uploads be found? | Several uploads of one file |

- **Permissions:** the runner's policy was enough for all seven on `cl1miniossl`.
- **Expected failure:** MinIO [documents](https://docs.min.io/aistor/developers/s3-api-compatibility/) that `ListMultipartUploads` needs the exact object name as prefix, unlike AWS. Three of the four checks of `S3-MPU-006` failed as expected, and its result is `DIFFERENT`. Cleanup always asks with the exact name.
- **`S3-OBJ-012` stays `UNKNOWN` against AWS:** the AWS page about signatures in links could not be read, and the others do not say what happens without a link or with a link for another file or request. Links are not written to any run file. The test waits 5 seconds for a link of 1 second to expire, so clocks that differ by more than about 4 seconds can make that check fail.

## New safety work

- **Deleting several files.** *Built.* The request names only registered files that carried this run's marker just before, plus one name of this run that did not exist just before. Each registered file is marked for deletion first, and cleanup confirms each separately. The extra name is not registered: an object that someone else wrote at exactly that name in this run's own bucket, in the moment before the request, would be deleted. The owner accepted this exception to safety rule 2 on 2026-12-27, for this one name only.

- **Unfinished uploads are resources.** *Built.* They take space but do not show up in a normal listing. Each is registered before it starts and aborted in cleanup. An upload cannot carry our marker, so it counts as ours only if it is for the registered key in a bucket that carries this run's marker. Cleanup finds it by listing, not by its ID, so a lost reply does not hide it. Each test first checks that it may list uploads.
- **Size.** Every part except the last must be at least 5 MiB on [AWS](https://docs.aws.amazon.com/AmazonS3/latest/userguide/qfacts.html). `S3-MPU-001`, `S3-MPU-003` and `S3-MPU-005` therefore need a profile that allows 6 MiB per object (`max_object_size_bytes`: 6291456). Changing a profile needs a new attestation by the owner.
- **Unusual names.** The credential and the adapter only allow object names starting with `avf-`. Names that start differently, such as a leading slash, stay out unless the owner widens that rule.
- **Free space.** Check that every drive has room before a run. The first object test failed because the cluster was full.

## The report

Each run writes `report.html`. It shows what the test is about, the outcome, each check with expected and observed values, every request in order with its answer, time and request ID, the equivalent AWS CLI command, the permissions the test needs, the result compared with AWS documentation, and the policies attached to the bucket and to the test user. Reading the user's own policy uses the request that `mc` calls AccountInfo, which worked in batch A. If a cluster does not answer it, the report says that the policy could not be read.

| Still missing | Added with |
|---|---|
| Policies that the tests set, for each user and bucket, and which requests they allowed or refused | The tenancy stage |
| A real [comparison with the previous AIStor release](../operations/upgrade-regression.md#compare-the-two-runs); built, but tried only on simulated releases | The first rerun on a new release |

## Done when

- Each scenario passes, or its failure is explained, on `cl1miniossl`, with nothing left behind.
- Each scenario has local tests for a lost reply, a refused request and an interruption after each write.
- The changes are independently reviewed before each batch runs on the cluster, and the owner authorizes each batch. Batch C missed this in part: the fixes after its review ran before anyone else had seen them.
