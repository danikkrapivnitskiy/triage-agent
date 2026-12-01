test_bug. The tests share one module-level `repo` and the listing test silently depends on the other tests having filled it; with random ordering (seed 48213) only one note exists when it runs.
The application behaves correctly (it lists what was saved); the evidence is the shared state and the hard-coded 3 in the test source, so reading the source is needed for a grounded verdict.
