# Development guidance

Read and follow [Coding Guidelines](pages/coding-guidelines.md) before making
development changes in this repository. That document is the canonical guide
for CMDB's development style, documentation, verification, and release ownership.

Apply these guidelines to new and modified files. Keep changes focused on the
requested task; existing content is not a reason to expand the scope into an
unrelated refactor.

## Workspace default

Work directly in the existing `/opt/dev/cmdb` checkout by default. Do not create
or switch to a Git worktree unless the user explicitly requests one.
