import subprocess
import time
from pathlib import Path

import pytest
import yaml

from container_health_exporter.exporter import Collector, Config

BUSYBOX = yaml.safe_load((Path(__file__).parents[1] / "upstreams.yaml").read_text())["test_images"]["busybox"]["image"]
HEALTH = ["--health-interval", "1s", "--health-retries", "1", "--health-start-period", "0s"]


def in_dind(docker, *args):
    host = docker.url.replace("http://", "tcp://")
    return subprocess.run(["docker", "--host", host, *args], check=True, capture_output=True, text=True).stdout


_created = set()


@pytest.fixture
def dind_containers(upstream):
    """Labelled containers inside the pinned dind (once per session), with and without health checks."""
    docker = upstream("docker")
    if docker.url in _created:
        return docker
    in_dind(docker, "pull", "--quiet", BUSYBOX)
    stack = ["--label", "com.docker.compose.project=contract", "--label", "com.docker.compose.service=web"]

    def run(name, *options, start=True):
        command = "run" if start else "create"
        detach = ["--detach"] if start else []
        in_dind(docker, command, *detach, "--name", name, *stack, *options, BUSYBOX, "sleep", "3600")

    run("healthy", "--label", "tier=critical", "--health-cmd", "true", *HEALTH)
    run("unhealthy", "--health-cmd", "false", *HEALTH)
    run("starting", "--health-cmd", "true", "--health-interval", "1h", "--health-start-period", "1h")
    run("plain")
    run("disabled", "--no-healthcheck")
    run("stopped-checked", "--health-cmd", "true", start=False)
    run("stopped-plain", start=False)
    run("ignored", "--label", "example.ignore=yes", "--health-cmd", "true", *HEALTH)
    run("0123456789ab_web", "--health-cmd", "true", *HEALTH)
    # A child grows until the kernel kills it at the 16M limit (no swap); the shell, the main process, lives on.
    oom = ["--memory", "16m", "--memory-swap", "16m"]
    grow = ["sh", "-c", "tail /dev/zero; sleep 3600"]
    in_dind(docker, "run", "--detach", "--name", "oom-child", *stack, *oom, BUSYBOX, *grow)
    _created.add(docker.url)
    settled = "healthy\nunhealthy\nhealthy\n"
    deadline = time.monotonic() + 60
    while health_of(docker, "healthy", "unhealthy", "0123456789ab_web") != settled:
        assert time.monotonic() < deadline, "dind containers did not reach their health states"
        time.sleep(1)
    return docker


def health_of(docker, *names):
    return in_dind(docker, "inspect", "--format", "{{.State.Health.Status}}", *names)


def scrape(docker, **env):
    return Collector(Config.from_env({"DOCKER_HOST": docker.url, **env})).collect()


def healthy_lines(metrics):
    return sorted(line for line in metrics.splitlines() if line.startswith("container_healthy{"))


@pytest.mark.contract
def test_reports_health_checks_of_containers_a_real_docker_runs(dind_containers):
    expected = [
        'container_healthy{container="0123456789ab_web",stack="contract",tier=""} 1',
        'container_healthy{container="healthy",stack="contract",tier="critical"} 1',
        'container_healthy{container="starting",stack="contract",tier=""} 0',
        'container_healthy{container="stopped-checked",stack="contract",tier=""} 0',
        'container_healthy{container="unhealthy",stack="contract",tier=""} 0',
    ]
    metrics = scrape(dind_containers, CONTAINER_LABELS="tier", IGNORE_LABEL="example.ignore")
    assert "container_health_up 1\n" in metrics
    assert healthy_lines(metrics) == expected


@pytest.mark.contract
def test_reports_a_container_left_under_a_temporary_compose_name_in_a_real_docker(dind_containers):
    metrics = scrape(dind_containers)
    leftovers = [line for line in metrics.splitlines() if line.startswith("container_leftover_name{")]
    assert leftovers == ['container_leftover_name{container="0123456789ab_web",stack="contract",service="web"} 1']


def oom_lines(metrics):
    return sorted(line for line in metrics.splitlines() if line.startswith("container_oom_killed{"))


@pytest.mark.contract
def test_reports_a_container_whose_child_process_was_oom_killed_in_a_real_docker(dind_containers):
    deadline = time.monotonic() + 60
    while in_dind(dind_containers, "inspect", "--format", "{{.State.OOMKilled}}", "oom-child") != "true\n":
        assert time.monotonic() < deadline, "the kernel did not OOM-kill oom-child's child process"
        time.sleep(1)
    assert in_dind(dind_containers, "inspect", "--format", "{{.State.Running}}", "oom-child") == "true\n"
    lines = oom_lines(scrape(dind_containers))
    assert 'container_oom_killed{container="oom-child",stack="contract"} 1' in lines
    assert 'container_oom_killed{container="plain",stack="contract"} 0' in lines
    assert 'container_oom_killed{container="stopped-plain",stack="contract"} 0' in lines
