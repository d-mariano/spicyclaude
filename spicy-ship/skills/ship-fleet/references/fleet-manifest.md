# Fleet manifest

One JSON file describes a fleet. Whoever plans the fleet, by hand or with `fleet_from_breakdown.py`, writes the trunk and, for each story, the
first four fields; `ship-fleet` fills in the rest as stories run, in place.

```json
{
  "trunk": "main",
  "stories": [
    {"id": "S1", "story": "stories/s1-schema.md", "depends_on": [], "status": "pending"},
    {"id": "S2", "story": "stories/s2-api.md", "depends_on": ["S1"], "status": "pending"},
    {"id": "S3", "story": "stories/s3-docs.md", "depends_on": [], "status": "pending"}
  ]
}
```

| Field | Written by | Meaning |
|---|---|---|
| `id` | planner | unique within the fleet |
| `story` | planner | path of the story file, shaped like `ship-it`'s example story, absolute or relative to the manifest's folder |
| `depends_on` | planner | ids of the stories whose code this one builds on |
| `status` | planner, then `ship-fleet` | `pending`, `running`, `needs_input`, `blocked` or `done` |
| `branch` | `ship-fleet` | the story's `ship/*` branch, set when it starts |
| `context` | `ship-fleet` | the name of the story's context folder, which lives in its worktree and is saved in git as `refs/ship-context/<name>`, and on the remote as the branch `ship-context/<name>`, until its pull request is merged |
| `worktree` | `ship-fleet` | where its runner worked; removed once its pull request is open |
| `pr` | `ship-fleet` | the pull request, once opened |
| `merged` | `ship-fleet` | `true` once that pull request is merged; stories behind it then start from the trunk, and its branch may be deleted |
| `approved_edits` | `ship-fleet` | protected files, such as `CLAUDE.md`, whose edits the user approved before the story started |
| `blocked_reason` | `ship-fleet` | why a blocked story stopped |

Here S1 and S3 start together on `main`, and S2 starts on S1's branch once S1 is done.

Two rules shape what a planner may write, and `fleet_plan.py` rejects a manifest that breaks them,
naming the story:

- List a story after every story it depends on.
- A story stacks on one branch. If it depends on several stories, one of them must depend on all
  the others, directly or through a chain, unless all of them are `merged`.
