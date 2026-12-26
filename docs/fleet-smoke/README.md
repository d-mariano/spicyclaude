# Fleet smoke test

Three throwaway stories for trying `ship-fleet` end to end. S1 and S2 start together on `main`; S3 depends on S1 and stacks on its branch. They write to a `smoke/` folder that is never merged, so the stories stay unimplemented and the fleet can be run again and again.

```
/spicy-ship:ship-fleet docs/fleet-smoke/fleet.json --no-pr
```

Always pass `--no-pr`. The stories' branches are pushed as they run even so. Afterwards put the fleet back with `--reset`, delete the `ship/*` branches it names, locally and on the remote, and discard the change to `fleet.json` if one remains.
