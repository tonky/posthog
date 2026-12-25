package replay

// A test that `@pytest.mark.skip` or `@unittest.skip` turns off is off on every platform:
// PostHog has no plugin, hook or subclass that lifts one. So a file CI recorded as skipped
// for that reason needs no run on a developer's Mac at every change (board note 162).
pipeline: components: [=~"^(base_(api|core|hogql|models|temporal)|py_.*|ee|dagster)$"]: literal_skips_everywhere: true
