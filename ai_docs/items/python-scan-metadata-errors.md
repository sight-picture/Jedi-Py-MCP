# python-scan-metadata-errors — Report filesystem metadata failures in Python scans

**row:** `python-scan-metadata-errors` · **pri:** `Medium` · **size:** `M` · **verified:** `57e3247e40296fc643976a3961f2ba24e0d614af`

## Anchors

- `src/python_refactor_mcp/util/file_filter.py`
- `src/python_refactor_mcp/tools/search/_helpers.py`
- `src/python_refactor_mcp/tools/navigation/outline.py`
- `tests/unit/test_file_enumeration_errors.py`

## Acceptance

- [ ] Unavailable entry metadata appears through the existing partial or strict scan failure channel.
- [ ] A truly absent path or wrong-kind path retains its existing validation behavior.

## Evidence

- Pre-existing, L2, P2, I5. CPython catches `DirEntry.is_dir()` failures outside the walk callback. Python 3.14 path predicates can also return false on a failed metadata lookup. A denied valid entry can disappear or be reported as the wrong kind.
- Witness with a readable sibling and a directory entry whose classification raises `OSError`. Exercise the explicit-path guards with failing metadata on a valid path.
