# Review lessons

[PR #3](https://github.com/OmiroAI/hermes-plugins/pull/3) — Scoped Drive media jobs

An empty folder scan asked for clarification after the planner had discarded its
conversation. Both explicit and conversational replies only accepted planning
pauses. Keep reply selection and control validation together in
`collaborator_drive/job_intake.py`. When returning from an empty scan,
`job_runner.py` restores the brief before adding the reply. Verify both paths
through completion with `test_empty_inventory_clarification_replans_same_job`
in the Drive plugin's `tests/test_jobs.py`.
