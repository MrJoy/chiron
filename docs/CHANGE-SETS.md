# Change sets

Use one `ChangeSet` for pull requests that must ship together. Give each
member a unique pull request identifier and a full lowercase Git commit ID
(40 or 64 hex digits). The caller verifies that each ID resolves to the
current pull request head. The helper checks the format offline.

```python
from harness.change_set import ChangeSet, Member

group = ChangeSet((
    Member("client#2", "b" * 40, depends_on=("api#1",), ready=True),
    Member("api#1", "a" * 40, interfaces=("schema.json",), ready=True),
))
assert [m.name for m in group.members] == ["api#1", "client#2"]
group = group.advance("api#1", "c" * 40, ["schema.json"])
assert not group.ready
# After fresh assessments of both members against this snapshot
group = group.record_review("api#1", "c" * 40, ready=True)
group = group.record_review("client#2", "b" * 40, ready=True)
assert group.ready
```

Members appear in dependency order. Empty sets, duplicate names, unknown
references and cycles raise `ValueError`. Readiness defaults to false.
The group is ready only when every member is ready and no review is stale.

Keep the returned snapshot after each update. On every head change, pass
the complete list of repository-relative changed paths since the previous
pin, including deletions and both names of renames. Interface paths match
exactly. A new pin clears that member's readiness. An interface change
also marks every other review stale, even outside the dependency chain.
An unrelated change cannot clear a peer's stale flag.

Only record fresh results for the current snapshot. The helper rejects a
mismatched member commit but cannot detect a replayed result for an
unchanged peer. Discard outstanding results when the group changes.
The caller owns storage and review evidence. This in-memory record grants
no merge authority and performs no Git or provider operations.
