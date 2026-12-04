# Copyright (C) 2022 - 2026 Synopsys, Inc. and ANSYS, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
#
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

import io
import logging
import os
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, PropertyMock, patch

import pytest
from ansys.hps.data_transfer.client.models import Operation, OperationState
from marshmallow.utils import missing

from ansys.hps.client.check_version import JMS_VERSIONS, HpsRelease
from ansys.hps.client.exceptions import HPSError
from ansys.hps.client.jms import JmsApi, ProjectApi
from ansys.hps.client.jms.resource import File, Project

log = logging.getLogger(__name__)


@pytest.fixture
def batch_download_setup(client, inactive_temporary_project):
    api = ProjectApi(client, inactive_temporary_project.id)
    files = api.create_files(
        [
            File(name="one", evaluation_path="one.txt", src=io.BytesIO(b"ab")),
            File(name="two", evaluation_path="two.txt", src=io.BytesIO(b"abcdef")),
        ]
    )
    return api, files


def test_download_files_download_and_progress(batch_download_setup, tmp_path):
    api, files = batch_download_setup
    progress = []

    result = api.download_files(files, str(tmp_path), progress.append)

    assert result == {
        files[0].id: str(tmp_path / "one.txt"),
        files[1].id: str(tmp_path / "two.txt"),
    }
    assert Path(result[files[0].id]).read_bytes() == b"ab"
    assert Path(result[files[1].id]).read_bytes() == b"abcdef"
    total_size = sum(file.size for file in files)
    assert len(progress) >= 2
    assert progress[0] == 0
    assert progress[-1] == total_size
    assert all(0 <= downloaded <= total_size for downloaded in progress)


def test_download_files_skips_files(batch_download_setup, tmp_path, caplog):
    api, files = batch_download_setup
    direct, empty = api.create_files(
        [
            File(name="direct", evaluation_path="external.txt", access_mode="direct_access"),
            File(name="empty", evaluation_path="empty.txt", hash=None),
        ]
    )

    result = api.download_files([files[0], direct, empty], str(tmp_path))

    assert result == {files[0].id: str(tmp_path / "one.txt")}
    assert (tmp_path / "one.txt").read_bytes() == b"ab"
    assert not (tmp_path / "external.txt").exists()
    assert not (tmp_path / "empty.txt").exists()


@pytest.mark.parametrize("file_count", [10, 100, 1000])
def test_download_files_large_batch(client, inactive_temporary_project, tmp_path, file_count):
    api = ProjectApi(client, inactive_temporary_project.id)
    payload = b"batch download test"
    files = api.create_files(
        [
            File(
                name=f"file-{index}",
                evaluation_path=f"file-{index}.txt",
                src=io.BytesIO(payload),
            )
            for index in range(file_count)
        ]
    )
    assert len(files) == file_count
    progress = []

    result = api.download_files(files, str(tmp_path), progress.append)

    assert result == {file.id: str(tmp_path / file.evaluation_path) for file in files}
    assert all(Path(path).read_bytes() == payload for path in result.values())
    assert progress[0] == 0
    assert progress[-1] == file_count * len(payload)


def test_files(client):
    jms_api = JmsApi(client)
    proj = jms_api.create_project(Project(name="rep_client_test_jms_FilesTest", active=False))
    project_api = ProjectApi(client, proj.id)

    cwd = os.path.dirname(__file__)
    example_dir = os.path.join(cwd, "..", "..", "examples", "mapdl_motorbike_frame")
    log.debug(f"example_dir: {example_dir}")

    # Create some files
    files = []
    mac_path = os.path.join(example_dir, "motorbike_frame.mac")
    files.append(
        File(name="mac", evaluation_path="motorbike_frame.mac", type="text/plain", src=mac_path)
    )
    res_path = os.path.join(example_dir, "motorbike_frame_results.txt")
    files.append(
        File(
            name="results",
            evaluation_path="motorbike_frame_results.txt",
            type="text/plain",
            src=res_path,
        )
    )
    files.append(File(name="img", evaluation_path="file000.jpg", type="image/jpeg", hash=None))
    files.append(File(name="out", evaluation_path="file.out", type="text/plain", hash=None))

    with open(mac_path, "rb") as f:
        file_object_string = f.read()
    files.append(
        File(
            name="file-object",
            evaluation_path="my-file.txt",
            type="text/plain",
            src=io.BytesIO(file_object_string),
        )
    )

    files_created = project_api.create_files(files)
    for file in files_created:
        assert file.created_by is not missing
        assert file.creation_time is not missing
        assert file.modified_by is not missing
        assert file.modification_time is not missing
        assert file.created_by == file.modified_by

    # Get files
    files_queried = project_api.get_files(content=True)

    # Compare file objects, comparing all attrs that are not missing on created file object
    attrs = [attr for attr in files[0].declared_fields() if getattr(files[0], attr) != missing]
    for f1, f2 in zip(files, files_queried, strict=False):
        for attr in attrs:
            assert getattr(f1, attr) == getattr(f2, attr)

    # Compare file contents
    with open(mac_path, "rb") as f:
        assert f.read() == files_queried[0].content
    with open(res_path, "rb") as f:
        assert f.read() == files_queried[1].content
    assert file_object_string == files_queried[4].content

    # verify that file size was correctly set
    assert os.path.getsize(mac_path) == files_queried[0].size
    assert os.path.getsize(res_path) == files_queried[1].size
    assert os.path.getsize(mac_path) == files_queried[4].size

    with tempfile.TemporaryDirectory() as tpath:
        # test chunked file download
        fpath = project_api.download_file(files_queried[0], tpath)
        with open(mac_path, "rb") as f, open(fpath, "rb") as sf:
            assert f.read() == sf.read()

        fpath = project_api.download_file(files_queried[1], tpath)
        with open(res_path, "rb") as f, open(fpath, "rb") as sf:
            assert f.read() == sf.read()

        # test download without streaming
        fpath = project_api.download_file(files_queried[0], tpath, stream=False)
        with open(mac_path, "rb") as f, open(fpath, "rb") as sf:
            assert f.read() == sf.read()

        # test progress handler
        def handler(current_size):
            print(f"{current_size * 1.0 / files_queried[0].size * 100.0}% completed")

        fpath = project_api.download_file(files_queried[0], tpath, progress_handler=handler)
        with open(mac_path, "rb") as f, open(fpath, "rb") as sf:
            assert f.read() == sf.read()

    # Delete project again
    jms_api.delete_project(proj)


def test_download_file_in_subdir(client, inactive_temporary_project):
    project_api = ProjectApi(client, inactive_temporary_project.id)

    files = [
        File(
            name="file",
            evaluation_path="subdir/file.txt",
            type="text/plain",
            src=io.BytesIO(b"This is my file"),
        )
    ]

    file = project_api.create_files(files)[0]

    with tempfile.TemporaryDirectory() as tpath:
        fpath = project_api.download_file(file, tpath)
        with open(fpath) as sf:
            assert "This is my file" == sf.read()


def test_download_file_with_correct_name(client, inactive_temporary_project):
    project_api = ProjectApi(client, inactive_temporary_project.id)

    files = [
        File(
            name="file",
            evaluation_path="test.txt",
            type="text/plain",
            src=io.BytesIO(b"This is my file"),
        )
    ]

    file = project_api.create_files(files)[0]

    with tempfile.TemporaryDirectory() as tpath:
        fpath = project_api.download_file(file, tpath, file_name="downloaded.txt")
        assert os.path.basename(fpath) == "downloaded.txt"
        with open(fpath) as sf:
            assert "This is my file" == sf.read()


def _write_file(file_path, size_in_mb):
    log.info(f"Generating file {file_path} with size {size_in_mb} MB")
    one_mb = 1024 * 1024  # 1MB
    with open(file_path, "wb") as f:
        for _ in range(size_in_mb):
            f.write(os.urandom(one_mb))


def test_file_download_progress(client, inactive_temporary_project):
    with tempfile.TemporaryDirectory() as temp_dir:
        file_path = os.path.join(temp_dir, "test_file.bin")
        _write_file(file_path, 300)

        project_api = ProjectApi(client, inactive_temporary_project.id)
        files = [
            File(
                name="file",
                evaluation_path="test_file.bin",
                type="application/octet-stream",
                src=file_path,
            )
        ]

        file = project_api.create_files(files)[0]

        progress = []

        def _progress_handler(file_size):
            progress.append(file_size)
            log.info(f"Progress: {file_size / 1024.0 / 1024.0: .1f} MB downloaded")

        d_path = project_api.download_file(
            file, temp_dir, file_name="downloaded.bin", progress_handler=_progress_handler
        )
        assert os.path.exists(d_path)
        assert os.path.getsize(d_path) == os.path.getsize(file_path)

        assert len(progress) >= 2
        assert progress[0] == 0
        assert progress[-1] == file.size

        for i in range(1, len(progress)):
            assert progress[i] >= 0
            assert progress[i] <= file.size
            assert progress[i] >= progress[i - 1]


def test_files_access_mode(client):
    jms_api = JmsApi(client)
    proj = jms_api.create_project(
        Project(name="rep_client_test_jms_FilesTest_access_mode", active=False)
    )
    project_api = ProjectApi(client, proj.id)

    cwd = os.path.dirname(__file__)
    example_dir = os.path.join(cwd, "..", "..", "examples", "mapdl_motorbike_frame")
    log.debug(f"example_dir: {example_dir}")

    # Create some files
    files = []
    mac_path = os.path.join(example_dir, "motorbike_frame.mac")
    files.append(
        File(
            name="mac",
            evaluation_path="motorbike_frame.mac",
            type="text/plain",
            src=mac_path,
            access_mode="direct_access",
        )
    )

    with open(mac_path, "rb") as f:
        file_object_string = f.read()
    files.append(
        File(
            name="file-object",
            evaluation_path="my-file.txt",
            type="text/plain",
            src=io.BytesIO(file_object_string),
        )
    )

    files_created = project_api.create_files(files)
    for file in files_created:
        assert file.created_by is not missing
        assert file.creation_time is not missing
        assert file.modified_by is not missing
        assert file.modification_time is not missing
        assert file.created_by == file.modified_by
        if file.access_mode is not missing:
            if file.name == "mac":
                assert file.access_mode == "direct_access"
            if file.name == "file-object":
                assert file.access_mode == "transfer"

    # Delete project again
    jms_api.delete_project(proj)


def test_update_files_logs_first_five_child_failures_when_upload_fails(caplog):
    client = MagicMock()
    failed_children = [
        Operation(
            id=f"child-{i}",
            state=OperationState.Failed,
            error=f"error {i}",
        )
        for i in range(7)
    ]
    client.data_transfer_api.copy.return_value = Operation(id="upload-op")
    client.data_transfer_api.wait_for.return_value = [
        Operation(id="upload-op", state=OperationState.Failed, children_detail=failed_children)
    ]
    files = [
        File(
            name=f"file-{i}",
            evaluation_path=f"file-{i}.txt",
            storage_id=f"file-{i}.txt",
            src=f"local-{i}.txt",
        )
        for i in range(7)
    ]
    project_api = ProjectApi(client, "project-id")

    caplog.set_level(logging.WARNING)
    with (
        patch.object(
            ProjectApi,
            "version",
            new_callable=PropertyMock,
            return_value=JMS_VERSIONS[HpsRelease.v1_2_0],
        ),
        pytest.raises(HPSError, match="Upload of files failed"),
    ):
        project_api.update_files(files)

    messages = caplog.messages
    child_warnings = [m for m in messages if m.startswith("Child operation failed")]
    assert len(child_warnings) == 5
    assert "child-0" in child_warnings[0]
    assert "2 more child operation errors not logged." in messages
