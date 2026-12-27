# Benchmark evidence and measurement plan

The README lists three distinct repositories for which generated PRs and validation diagnostics were available. The historical benchmark screenshot provides the aggregate counts for PR #25; the other PR bodies provide validation outcomes but not complete per-finding or elapsed-time telemetry. Neither total modified files nor syntax log lines are a repair count. No timing is inferred from PR creation timestamps.

## Failure evidence

- [Benchmark #2](https://github.com/udarshcodes/codesentinel-benchmark/pull/2): Node assertions, Go execution permissions and Rust empty-average test failed. Later benchmark #25 passed those language suites but still required security, compatibility and dependency-cycle review.
- [Portfolio #8](https://github.com/udarshcodes/portfolio/pull/8): lint failed and tests were skipped despite a successful build.
- [Setu #7](https://github.com/udarshcodes/setu/pull/7): four tests passed, but incompatible dependency upgrades were restored and remain review items.

## Next controlled evaluation

Use the same CodeSentinel release and sandbox digest for five to ten distinct target repositories. Record the target commit SHA, task ID (not viewer credentials), worker attempts, start/end timestamps including approval and queue delays, findings before/after grouping, application attempts, scan-cleared and mapped-test-pass counts, blocking review counts, advisory counts, test outcomes and PR URL. Publish failures and no-PR runs as well as successful submissions. Report wall time and active worker time separately. Repeat across the same revisions to assess variability.

The benchmark, Portfolio and Setu are existing subjects; additional candidates include QuantumLens and CodeForge, which need fresh authorized runs. Do not count planned targets as evaluated.
