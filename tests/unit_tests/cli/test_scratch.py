import os
import stat
import uuid
from collections.abc import Generator
from pathlib import Path
from unittest.mock import ANY, MagicMock, Mock, call, patch

import pytest
from git import Repo

from blueapi.cli.scratch import ensure_repo, scratch_install, setup_scratch
from blueapi.config import ScratchConfig, ScratchRepository
from blueapi.utils import get_owner_gid


@pytest.fixture
def directory_path_with_sgid(tmp_path: Path) -> Path:
    os.chmod(
        tmp_path,
        os.stat(tmp_path).st_mode + stat.S_ISGID,
    )
    return tmp_path


@pytest.fixture
def file_path(directory_path_with_sgid: Path) -> Generator[Path]:
    file_path = directory_path_with_sgid / str(uuid.uuid4())
    with file_path.open("w") as stream:
        stream.write("foo")
    yield file_path
    os.remove(file_path)


@pytest.fixture
def nonexistent_path(directory_path_with_sgid: Path) -> Path:
    file_path = directory_path_with_sgid / str(uuid.uuid4())
    assert not file_path.exists()
    return file_path


@patch("blueapi.cli.scratch.Popen")
def test_scratch_install_installs_path(
    mock_popen: Mock,
    directory_path_with_sgid: Path,
):
    mock_process = Mock()
    mock_process.returncode = 0
    mock_popen.return_value = mock_process

    scratch_install(directory_path_with_sgid, timeout=1.0)

    mock_popen.assert_called_once_with(
        ["uv", "pip", "install", "-e", str(directory_path_with_sgid)]
    )


def test_scratch_install_fails_on_file(file_path: Path):
    with pytest.raises(KeyError):
        scratch_install(file_path, timeout=1.0)


def test_scratch_install_fails_on_nonexistent_path(nonexistent_path: Path):
    with pytest.raises(KeyError):
        scratch_install(nonexistent_path, timeout=1.0)


@patch("blueapi.cli.scratch.Popen")
@pytest.mark.parametrize("code", [1, 2, 65536])
def test_scratch_install_fails_on_non_zero_exit_code(
    mock_popen: Mock,
    directory_path_with_sgid: Path,
    code: int,
):
    mock_process = Mock()
    mock_process.returncode = code
    mock_popen.return_value = mock_process

    with pytest.raises(RuntimeError):
        scratch_install(directory_path_with_sgid, timeout=1.0)


@pytest.fixture
def locked_and_other_repos(tmp_path: Path) -> tuple[Path, Path]:
    locked = tmp_path / "village_bluesky"
    other = tmp_path / "dodal"
    locked.mkdir()
    other.mkdir()
    (locked / "uv.lock").write_text("")
    return locked, other


def _successful_process() -> Mock:
    process = Mock()
    process.returncode = 0
    return process


@patch("blueapi.cli.scratch.Popen")
def test_scratch_install_with_locked_repo_syncs_then_installs_without_deps(
    mock_popen: Mock,
    locked_and_other_repos: tuple[Path, Path],
):
    locked, other = locked_and_other_repos
    mock_popen.return_value = _successful_process()

    scratch_install(locked, other, timeout=1.0, locked_repo=locked)

    assert mock_popen.call_count == 2
    sync_args = mock_popen.call_args_list[0].args[0]
    assert sync_args == [
        "uv",
        "sync",
        "--directory",
        str(locked),
        "--locked",
        "--inexact",
    ]
    assert mock_popen.call_args_list[1] == call(
        ["uv", "pip", "install", "--no-deps", "-e", str(other)]
    )


@patch("blueapi.cli.scratch.Popen")
def test_scratch_install_fails_if_lock_file_missing(
    mock_popen: Mock,
    locked_and_other_repos: tuple[Path, Path],
):
    locked, other = locked_and_other_repos
    (locked / "uv.lock").unlink()

    with pytest.raises(FileNotFoundError, match="uv.lock"):
        scratch_install(locked, other, timeout=1.0, locked_repo=locked)

    mock_popen.assert_not_called()


@patch("blueapi.cli.scratch.Popen")
def test_scratch_install_stops_if_uv_sync_fails(
    mock_popen: Mock,
    locked_and_other_repos: tuple[Path, Path],
):
    locked, other = locked_and_other_repos
    mock_popen.return_value.returncode = 1

    with pytest.raises(RuntimeError, match="Exit Code: 1"):
        scratch_install(locked, other, timeout=1.0, locked_repo=locked)

    mock_popen.assert_called_once()


@patch("blueapi.cli.scratch.ensure_repo")
@patch("blueapi.cli.scratch.scratch_install")
def test_setup_scratch_passes_locked_repo(
    mock_scratch_install: Mock,
    mock_ensure_repo: Mock,
    directory_path_with_sgid: Path,
):
    config = ScratchConfig(
        root=directory_path_with_sgid,
        repositories=[
            ScratchRepository(name="foo", remote_url="http://example.com/foo.git"),
            ScratchRepository(
                name="bar", remote_url="http://example.com/bar.git", use_uv_lock=True
            ),
        ],
    )
    setup_scratch(config, install_timeout=120.0)

    mock_scratch_install.assert_called_once_with(
        directory_path_with_sgid / "foo",
        directory_path_with_sgid / "bar",
        timeout=120.0,
        locked_repo=directory_path_with_sgid / "bar",
    )


@patch("blueapi.cli.scratch.Repo")
def test_repo_not_cloned_and_validated_if_found_locally(
    mock_repo: Mock,
    directory_path_with_sgid: Path,
):
    repo = MagicMock(spec=Repo)
    # No branch is specified so raise error if branches are checked
    del repo.heads
    mock_repo.return_value = repo

    ensure_repo("http://example.com/foo.git", directory_path_with_sgid)
    mock_repo.assert_called_once_with(directory_path_with_sgid)
    mock_repo.clone_from.assert_not_called()


@patch("blueapi.cli.scratch.Repo")
def test_repo_cloned_if_not_found_locally(
    mock_repo: Mock,
    nonexistent_path: Path,
):
    repo = MagicMock(spec=Repo)
    # No branch is specified so raise error if branches are checked
    del repo.heads
    mock_repo.clone_from.return_value = repo

    ensure_repo("http://example.com/foo.git", nonexistent_path)
    mock_repo.assert_not_called()
    mock_repo.clone_from.assert_called_once_with(
        "http://example.com/foo.git",
        nonexistent_path,
        branch=None,
        filter="blob:none",
    )


@patch("blueapi.cli.scratch.Repo")
def test_repo_cloned_with_correct_umask(
    mock_repo: Mock,
    directory_path_with_sgid: Path,
):
    repo_root = directory_path_with_sgid / "foo"
    file_path = repo_root / "a"

    def write_repo_files():
        repo_root.mkdir()
        with file_path.open("w") as stream:
            stream.write("foo")

    mock_repo.clone_from.side_effect = lambda url, path, branch, filter: (
        write_repo_files()
    )

    ensure_repo("http://example.com/foo.git", repo_root)
    assert file_path.exists()
    assert file_path.is_file()
    st = os.stat(file_path)
    assert st.st_mode & stat.S_IWGRP


def test_repo_discovery_errors_if_file_found_with_repo_name(file_path: Path):
    with pytest.raises(KeyError):
        ensure_repo("http://example.com/foo.git", file_path)


@patch("blueapi.cli.scratch.Repo")
def test_cloned_repo_changes_to_new_branch(mock_repo, tmp_path: Path):
    repo = MagicMock(name="ClonedRepo", spec=Repo)
    repo.heads.demo = None
    mock_repo.clone_from.return_value = repo

    ensure_repo("http://example.com/foo.git", tmp_path / "demo_branch", "demo")

    mock_repo.clone_from.assert_called_once_with(
        "http://example.com/foo.git",
        ANY,
        branch="demo",
        filter="blob:none",
    )


@patch("blueapi.cli.scratch.Repo")
def test_existing_repo_not_changed_to_existing_branch(mock_repo, tmp_path: Path):
    (tmp_path / "demo_branch").mkdir()

    ensure_repo("http://example.com/foo.git", tmp_path / "demo_branch", "demo")

    mock_repo.assert_called_once_with(tmp_path / "demo_branch")
    mock_repo.clone_from.assert_not_called()


@patch("blueapi.cli.scratch.Repo")
def test_existing_repo_not_changed_to_new_branch(mock_repo, tmp_path: Path):
    (tmp_path / "demo_branch").mkdir()
    repo = MagicMock(name="ExistingRepo", spec=Repo)
    repo.heads.demo = None
    mock_repo.return_value = repo

    ensure_repo("http://example.com/foo.git", tmp_path / "demo_branch", "demo")

    mock_repo.clone_from.assert_not_called()
    repo.create_head.assert_not_called()


@patch("blueapi.cli.scratch.Repo")
@patch("blueapi.cli.scratch.LOGGER")
def test_existing_repo_state_checked(
    mock_logger: MagicMock, mock_repo: MagicMock, tmp_path: Path
):
    repo = mock_repo.return_value
    repo.head.commit.name_rev = "current"
    repo.refs = {"demo": Mock()}

    ensure_repo("http://example.com/foo.git", tmp_path, "demo")

    mock_logger.warning.assert_called_once_with(
        "Repository %s not at target revision: %r instead of %r",
        tmp_path.name,
        repo.head.commit.name_rev,
        "demo",
    )


@patch("blueapi.cli.scratch.Repo")
@patch("blueapi.cli.scratch.LOGGER")
def test_existing_repo_unknown_revision(
    mock_logger: MagicMock, mock_repo: MagicMock, tmp_path: Path
):
    repo = mock_repo.return_value
    repo.head.commit.name_rev = "current"
    repo.refs = {}

    ensure_repo("http://example.com/foo.git", tmp_path, "demo")

    mock_logger.warning.assert_called_once_with(
        "Target revision %r not found",
        "demo",
    )


def test_setup_scratch_fails_on_nonexistent_root(
    nonexistent_path: Path,
):
    config = ScratchConfig(root=nonexistent_path, repositories=[])
    with pytest.raises(KeyError):
        setup_scratch(config)


def test_setup_scratch_fails_on_non_directory_root(
    file_path: Path,
):
    config = ScratchConfig(root=file_path, repositories=[])
    with pytest.raises(KeyError):
        setup_scratch(config)


def test_setup_scratch_fails_on_non_sgid_root(
    tmp_path: Path,
):
    config = ScratchConfig(root=tmp_path, repositories=[], required_gid=1000)
    with pytest.raises(PermissionError):
        setup_scratch(config)


def test_setup_scratch_passes_without_required_gid(
    directory_path_with_sgid: Path,
):
    config = ScratchConfig(root=directory_path_with_sgid, repositories=[])
    setup_scratch(config)

    assert True


def test_setup_scratch_fails_on_wrong_gid(
    directory_path_with_sgid: Path,
):
    config = ScratchConfig(
        root=directory_path_with_sgid,
        required_gid=12345,
        repositories=[],
    )
    assert get_owner_gid(directory_path_with_sgid) != 12345
    with pytest.raises(PermissionError):
        setup_scratch(config)


def test_setup_scratch_fails_on_blueapi_included(
    directory_path_with_sgid: Path,
):
    b = ScratchRepository.model_construct(
        name="blueapi",
        remote_url="https://github.com/DiamondLightSource/blueapi.git",
    )
    config = ScratchConfig.model_construct(
        root=directory_path_with_sgid,
        required_gid=12345,
        repositories=[b],
    )
    assert get_owner_gid(directory_path_with_sgid) != 12345
    with pytest.raises(PermissionError):
        setup_scratch(config)


@pytest.mark.skip(
    reason="""
We can't chown a tempfile in all environments, in particular it
seems to be broken in GH actions at the moment. We should
rewrite these tests to use mocks.

See https://github.com/DiamondLightSource/blueapi/issues/770
"""
)
def test_setup_scratch_succeeds_on_required_gid(
    directory_path_with_sgid: Path,
):
    # We may not own the temp root in some environments
    root = directory_path_with_sgid / "a-root"
    os.makedirs(root)
    os.chown(root, uid=12345, gid=12345)
    config = ScratchConfig(
        root=root,
        required_gid=12345,
        repositories=[],
    )
    assert get_owner_gid(root) == 12345
    setup_scratch(config)


@patch("blueapi.cli.scratch.ensure_repo")
@patch("blueapi.cli.scratch.scratch_install")
def test_setup_scratch_iterates_repos(
    mock_scratch_install: Mock,
    mock_ensure_repo: Mock,
    directory_path_with_sgid: Path,
):
    config = ScratchConfig(
        root=directory_path_with_sgid,
        repositories=[
            ScratchRepository(name="foo", remote_url="http://example.com/foo.git"),
            ScratchRepository(
                name="bar",
                remote_url="http://example.com/bar.git",
                target_revision="demo",
            ),
        ],
    )
    setup_scratch(config, install_timeout=120.0)

    mock_ensure_repo.assert_has_calls(
        [
            call("http://example.com/foo.git", directory_path_with_sgid / "foo", None),
            call(
                "http://example.com/bar.git", directory_path_with_sgid / "bar", "demo"
            ),
        ]
    )

    mock_scratch_install.assert_has_calls(
        [
            call(
                directory_path_with_sgid / "foo",
                directory_path_with_sgid / "bar",
                timeout=120.0,
                locked_repo=None,
            ),
        ]
    )


@patch("blueapi.cli.scratch.ensure_repo")
@patch("blueapi.cli.scratch.scratch_install")
def test_setup_scratch_continues_after_failure(
    mock_scratch_install: Mock,
    mock_ensure_repo: Mock,
    directory_path_with_sgid: Path,
):
    config = ScratchConfig(
        root=directory_path_with_sgid,
        repositories=[
            ScratchRepository(
                name="foo",
                remote_url="http://example.com/foo.git",
            ),
            ScratchRepository(
                name="bar",
                remote_url="http://example.com/bar.git",
            ),
            ScratchRepository(
                name="baz",
                remote_url="http://example.com/baz.git",
            ),
        ],
    )
    mock_ensure_repo.side_effect = [None, RuntimeError("bar"), None]
    with pytest.raises(
        RuntimeError, match="Failed to clone", check=lambda e: str(e.__cause__) == "bar"
    ):
        setup_scratch(config)
