# Factory checker regression evidence

Run `python3 -m unittest discover -s scripts -p 'test_*.py'` from the root.
For each change below, the parent is the pre-fix revision. Replay by copying
the changed tests onto that parent in a disposable checkout. The commit that
adds each section contains its corresponding tested fix.

## Isolated contract tests and discovery

At db16c78 the 51 tests missed 13 of 24 selected changes to the checker.
The fixture often had several reasons to fail, so removing a rule could go
unnoticed. The 13 tests starting with `test_extra_arch` isolate upstream
obligations, illegal links, tag types, retired code, slow-suite selection,
matrix failure and invalid option combinations. The extended suite passed
64 tests and detected all 24 changes in the same focused experiment. This
sample measures those specific changes only. CI runs explicit discovery and
rejects an empty suite, since default discovery at the root found no tests.

## Verdict provenance and matrix safety

On ac20536, `test_only_canonical_verdict_table_counts` accepted a moved
report because every acceptance document supplied rows. The header and
visible cells of the current report now determine evidence.
`test_refuse_mixed_cli_modes` found that impact skipped an explicit gate.
`test_matrix_protects_input_and_preserves_edits` exposed missing read-only
validation, and the isolated input collision probe replaced requirements.
`test_interrupted_matrix_write_is_atomic` showed writes bypassed atomic
replacement. The checker now validates options and destinations, verifies
generated content and publishes a completed file. All 68 tests passed.

## Graph integrity, scope and interface regression

On adc2079, `test_links_must_be_complete_and_impact_must_fail_closed`
found that partial or invalid dependency lists could produce a suite choice.
`test_duplicate_requirement_fields_and_formatted_links` exposed first-value
wins. `test_component_scope_never_hides_missing_upstream` found that a
missing owner was treated as a different owner. The checker now validates
whole tokens and singleton fields and limits scoping to downstream coverage.
`test_interface_needs_endpoints_and_design_realization` and
`test_interface_regression_before_design_keeps_related_acceptance` exposed
an incomplete interface and missing AT candidates. Interface checks now
require distinct endpoints and design realization. Changed interfaces
supply both endpoint and requirement links for regression. All 73 tests
passed, including early specification and pending sibling controls.

## Inventory and execution

On e0f1442, `test_source_inventory_and_exemption_reasons` found that an
untagged .mts file, bare exemption, string and partial ID escaped detection.
`test_tags_must_come_from_test_code` and
`test_bad_tag_cannot_hide_beside_valid_tag` exposed documentation,
fixtures and partial tags supplying automation. The scanner now uses
comment markers, complete tokens and an explicit source inventory.
`test_mixed_languages_and_reviewed_assets` exercises the new configuration.

The comment-only fixture still passes structural trace checks but collects
zero tests. `RunEvidenceTest` now demonstrates that it fails execution
verification and checks parameterized cases, missing or skipped results,
wrong file mappings, duplicate records and incomplete branch coverage.
A temporary two-test Python project also passed the verifier with real
unittest discovery and outcomes plus coverage.py branch JSON. All 86
factory tests and 17 external audit targets passed. The checker suite
detected all 24 selected changes again.
