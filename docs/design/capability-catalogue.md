# Capability catalogue design

## Purpose

The capability catalogue is the framework's versioned source of truth for what is known about each S3 API operation and AIStor feature, and which test scenarios exercise it.

It separates three related but different things:

1. **API operation:** a protocol operation such as PutObject.
2. **Capability:** a behavior or feature such as conditional PUT, object versioning, or legal hold.
3. **Scenario:** a concrete test with setup, actions, assertions, and cleanup.

One API can map to many capabilities and many scenarios. One scenario may exercise multiple APIs.

## Support classification

| Classification | Definition |
|---|---|
| DOCUMENTED_SUPPORTED | Explicitly listed as supported in the applicable AIStor documentation |
| DOCUMENTED_UNSUPPORTED | Explicitly listed as unsupported |
| DOCUMENTED_DIFFERENCE | Supported with a documented deviation or constraint |
| CONDITIONAL | Requires a feature, license, build, KMS, IDP, configuration, or other prerequisite |
| OBSERVED_SUPPORTED | Not clearly classified in documentation but reproducibly passes a defined test |
| OBSERVED_UNSUPPORTED | Reproducibly unavailable, but not explicitly documented as unsupported |
| UNKNOWN | Insufficient documentation or test evidence |
| NOT_APPLICABLE | Does not apply to the selected product/profile |

Observed results do not silently overwrite documented status. Store both separately and flag conflicts for review.

## Test outcome vocabulary

PASS, FAIL, PARTIAL, UNSUPPORTED, SKIPPED, INCONCLUSIVE, ERROR.

A documented unsupported capability should normally produce UNSUPPORTED at scenario level, not FAIL. A supported operation that returns an expected authorization denial in a negative test can PASS.

## Catalogue fields

Minimum fields:
- stable capability ID;
- domain and subdomain;
- AWS operation name, if applicable;
- AIStor feature name;
- protocol/interface (S3, AIStor Admin, external service);
- support classification;
- product edition and version range;
- source URL, source title, access date, and quoted/paraphrased evidence note;
- prerequisites and configuration dependencies;
- required IAM actions and resource scope;
- scenario IDs;
- profile membership and risk level;
- expected result and postcondition;
- known differences and caveats;
- review status and catalogue revision.

## Version applicability

Never label a capability simply "supported" without context. Record the AIStor version/build tested or documented. Documentation changes can alter expectations independently of product behavior; retain the source snapshot or revision metadata where practical.

## Coverage metrics

Report separately:
- operation inventory coverage;
- documented support classification coverage;
- scenario implementation coverage;
- scenario execution coverage;
- assertion coverage;
- feature-combination coverage.

Do not use one aggregate percentage to conceal gaps. A single PutObject test does not imply coverage of all PutObject headers, checksums, encryption modes, multipart interactions, or concurrency behavior.
