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

import logging
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from ansys.hps.client.jms import Permission, Project
from examples.api_helper import api_helper


def test_show_project_logs_permissions_even_without_tasks(monkeypatch, caplog):
    now = datetime.now(timezone.utc)
    project = Project(
        id="project-1",
        name="demo",
        creation_time=now,
        modification_time=now,
        statistics={"eval_status": {}},
    )

    class FakeProjectApi:
        def __init__(self, client, project_id):
            pass

        def get_permissions(self):
            return [
                Permission(permission_type="user", value_name="alice", role="writer"),
                Permission(permission_type="anyone", role="reader"),
            ]

        def get_tasks(self, **kwargs):
            return []

    monkeypatch.setattr(api_helper, "ProjectApi", FakeProjectApi)

    api_helper._show_project(
        object(), object(), project, SimpleNamespace(remove=None, verbose=False)
    )

    assert "Permissions:" in caplog.text
    assert "alice" in caplog.text
    assert "writer" in caplog.text
    assert "anyone" in caplog.text


@pytest.mark.parametrize("show_healthy", [False, True])
def test_check_rms_logs_healthy_scaler_and_queue(monkeypatch, caplog, show_healthy):
    scaler = SimpleNamespace(
        id="scaler-1",
        host_id="host-1",
        host_name="compute-host",
        build_info={"version": "1.2.3"},
    )
    crs = SimpleNamespace(id="crs-1", name="cpu-queue", scaler_id="scaler-1")
    queue = SimpleNamespace(
        name="normal",
        node_groups=[],
        additional_props={"max_nodes": 4, "supported_products": ["product"]},
    )
    cluster_info = SimpleNamespace(queues=[queue], nodes=[])

    class FakeRmsApi:
        def __init__(self, client):
            pass

        def get_scalers_count(self):
            return 1

        def get_scalers(self, *, limit, offset):
            return [scaler][offset : offset + limit]

        def get_compute_resource_sets_count(self):
            return 1

        def get_compute_resource_sets(self, *, limit, offset):
            return [crs][offset : offset + limit]

        def get_cluster_info(self, crs_id):
            return cluster_info

    monkeypatch.setattr(api_helper, "RmsApi", FakeRmsApi)
    caplog.set_level(logging.INFO)

    api_helper.check_rms(
        object(), SimpleNamespace(filter=None, verbose=True, show_healthy=show_healthy)
    )

    if show_healthy:
        assert "Healthy CRS sets" in caplog.text
        assert "Scaler scaler-1: host-1 compute-host version=1.2.3" in caplog.text
        assert "cpu-queue: crs-1" in caplog.text
        assert "normal -> 0/0 cores reserved" in caplog.text
        assert "max_nodes: 4" in caplog.text
    else:
        assert "Healthy CRS sets" not in caplog.text
        assert "Scaler scaler-1" not in caplog.text


def test_parse_rms_show_healthy():
    args = api_helper._parse_args(["rms", "--show-healthy"])

    assert args.show_healthy
