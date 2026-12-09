# Fleet dogfood

Three small stories for trying `ship-fleet` end to end: S1 and S2 touch different files and start together on the trunk, S3 depends on S1 and stacks on its branch. Run it from the repository root on the branch the manifest names as its trunk, then reset every `status` to `pending` and drop the added keys to run it again.

```
/spicy-ship:ship-fleet docs/dogfood-fleet/fleet.json --max-parallel=2
```

Add `--no-pr` to skip the pull requests. S3's acceptance criteria run `claude plugin validate`, so allow `Bash(claude plugin validate *)` for an unattended run.
