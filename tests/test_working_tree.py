"""The working tree of a git repository in the review of changes."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from toad.screens.permissions import ReviewScreen
from toad.working_tree import read_working_tree

from test_review_changes import edit, turn
from test_ui_contract import drive, screen_text
from test_ui_contract import project  # noqa: F401
from ui_support import make_app, wait_for


def git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    return root


def changes(root: Path, project: Path | None = None) -> dict[str, tuple]:
    tree = read_working_tree(project or root)
    assert tree is not None
    return {
        Path(change.path).relative_to(root.resolve()).as_posix(): (
            change.before,
            change.after,
            change.note,
        )
        for change in tree.changes
    }


def test_not_a_repository(tmp_path):
    assert read_working_tree(tmp_path) is None


def test_before_the_first_commit(repo):
    (repo / "new.py").write_text("x\n")
    (repo / "staged.py").write_text("s\n")
    git(repo, "add", "staged.py")
    assert changes(repo) == {"new.py": (None, "x\n", ""), "staged.py": (None, "s\n", "")}


def test_against_the_last_commit(repo):
    for name in ("kept.py", "edited.py", "staged.py", "deleted.py", "moved.py"):
        (repo / name).write_text(f"{name}\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "one")
    (repo / "edited.py").write_text("edited\n")
    (repo / "staged.py").write_text("staged\n")
    git(repo, "add", "staged.py")
    (repo / "deleted.py").unlink()
    git(repo, "mv", "moved.py", "renamed.py")
    (repo / "untracked.py").write_text("u\n")
    (repo / "binary.bin").write_bytes(b"\0\1")
    assert changes(repo) == {
        "edited.py": ("edited.py\n", "edited\n", ""),
        # A repository whose only change is staged is not clean
        "staged.py": ("staged.py\n", "staged\n", ""),
        "deleted.py": ("deleted.py\n", "", ""),
        "moved.py": ("moved.py\n", "", ""),
        "renamed.py": (None, "moved.py\n", ""),
        "untracked.py": (None, "u\n", ""),
        "binary.bin": (None, "", "Binary file"),
    }


def test_what_a_commit_would_record(repo, tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text("secret\n")
    (repo / "masked.py").write_text("a\n")
    (repo / "empty.py").write_text("")
    (repo / "mode.sh").write_text("x\n")
    (repo / "link").symlink_to("masked.py")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "one")
    # Staged, then put back in the working copy
    (repo / "masked.py").write_text("b\n")
    git(repo, "add", "masked.py")
    (repo / "masked.py").write_text("a\n")
    (repo / "empty.py").unlink()
    (repo / "mode.sh").chmod(0o755)
    (repo / "link").unlink()
    (repo / "link").symlink_to(outside)
    (repo / "new-link").symlink_to(outside)
    found = changes(repo)
    assert found["masked.py"] == ("a\n", "b\n", "")
    assert found["empty.py"] == (None, "", "Deleted")
    assert found["mode.sh"] == (None, "", "Mode 100644 is now 100755")
    # A link is where it points, and never what it points to
    assert found["link"] == ("masked.py", str(outside), "")
    assert found["new-link"] == (None, str(outside), "")


def test_conflict_is_against_this_side(repo):
    (repo / "c.py").write_text("base\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "checkout", "-q", "-b", "other")
    (repo / "c.py").write_text("theirs\n")
    git(repo, "commit", "-q", "-am", "theirs")
    git(repo, "checkout", "-q", "-")
    (repo / "c.py").write_text("ours\n")
    git(repo, "commit", "-q", "-am", "ours")
    # The merge stops at the conflict, with an exit code that is not 0
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t"]
        + ["merge", "-q", "other"],
        capture_output=True,
    )
    tree = read_working_tree(repo)
    (change,) = tree.changes
    assert change.before == "ours\n" and change.detail == "conflict"
    assert "theirs" in change.after


def test_file_through_a_folder_that_links_outside(repo, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.py").write_text("secret\n")
    (repo / "dir").mkdir()
    (repo / "dir" / "a.py").write_text("a\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "one")
    (repo / "dir" / "a.py").unlink()
    (repo / "dir").rmdir()
    (repo / "dir").symlink_to(outside)
    found = changes(repo)
    assert all("secret" not in str(value) for value in found.values())


def test_failure_of_git_is_not_a_missing_repository(repo, monkeypatch):
    from toad import working_tree

    run = working_tree._Git.run

    def failing(self, *args, **kwargs):
        return None if args[0] == "status" else run(self, *args, **kwargs)

    monkeypatch.setattr(working_tree._Git, "run", failing)
    tree = read_working_tree(repo)
    assert tree is not None and tree.error and tree.changes == []


def test_path_of_the_repository_ends_in_a_space(tmp_path):
    root = tmp_path / "repo "
    root.mkdir()
    git(root, "init", "-q")
    (root / "a.py").write_text("a\n")
    assert list(changes(root)) == ["a.py"]


def test_whole_repository_from_a_folder_in_it(repo):
    (repo / "sub").mkdir()
    (repo / "top.py").write_text("t\n")
    assert "top.py" in changes(repo, repo / "sub")


def test_review_lists_the_turn_and_the_tree(project):
    git(project, "init", "-q")
    (project / "dirty.py").write_text("from before the turn\n")

    async def steps(pilot) -> None:
        # A turn that read and changed nothing
        conversation, agent = await turn(pilot)
        await pilot.press("ctrl+t")
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, ReviewScreen))
        await wait_for(pilot, lambda: "dirty.py" in screen_text(pilot.app))
        text = screen_text(pilot.app)
        listed = [str(option.prompt) for option in pilot.app.screen.navigator.options]
        assert listed[:2] == ["This turn", "No changes"]
        assert "Working tree (whole repository)" in text

    drive(make_app(project, mode=None), steps)


def test_review_of_a_turn_with_edits_and_no_repository(project):
    async def steps(pilot) -> None:
        conversation, agent = await turn(pilot, edit(1, "completed", ("a.py", "", "x\n")))
        await pilot.press("ctrl+t")
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, ReviewScreen))
        await wait_for(pilot, lambda: "not a git repository" in screen_text(pilot.app))
        assert "a.py" in screen_text(pilot.app)

    drive(make_app(project, mode=None), steps)
