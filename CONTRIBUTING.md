# Guide to Contributing

Thank you for your interesting in improving Toad!

If you are thinking of fixing a bug or contributing a feature, please open a Discussion first.
You will be asked for a link to the discussion when you contribute a PR.

TODO: add technical help

## CI on pull requests

Draft PRs skip the test suite by default. Add `run-ci` to a draft to run the full
suite on Ubuntu for its current commit. A later push to the draft does not run it;
remove the label and add it again to test that commit. Marking a PR ready for review
runs the suite, unless the same commit, merged with the same `main`, has passed.
Updates to ready PRs run it too.

Run the full suite on macOS locally before a PR is marked ready. The macOS job on
GitHub is manual: choose "Run workflow" for Tests on the Actions page, and the branch
to test. It tests the branch without merging it with `main`.
