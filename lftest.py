#! /usr/bin/env python3
# -*- coding: utf-8; py-indent-offset: 4 -*-
#
# Author:  Linuxfabrik GmbH, Zurich, Switzerland
# Contact: info (at) linuxfabrik (dot) ch
#          https://www.linuxfabrik.ch/
# License: The Unlicense, see LICENSE file.

# https://github.com/Linuxfabrik/lib/blob/main/CONTRIBUTING.md

"""Provides test functions for unit tests."""

import atexit
import contextlib
import json
import os
import re
import shlex
import shutil
import sys
import tempfile

from . import base, disk, shell

__author__ = 'Linuxfabrik GmbH, Zurich/Switzerland'
__version__ = '2026122201'


def attach_each(test_class, items, action, id_func=str):
    """Attach one ``test_<id>`` method per item to a ``unittest.TestCase``
    subclass.

    Sister of :func:`attach_tests`. Where ``attach_tests`` works on a
    TESTS list of dicts that ``run()`` knows how to execute,
    ``attach_each`` accepts an arbitrary iterable plus a callable that
    decides what to do with each item. Useful for container-image
    matrices, file-based fixtures with stateful per-item setup, and
    any other pattern that doesn't fit the TESTS-dict shape.

    Like ``attach_tests``, this materialises one real test method per
    item so unittest counts and names them individually instead of
    collapsing the whole loop into a single ``test`` method.

    Parameters
    ----------
    test_class : type
        a ``unittest.TestCase`` subclass.
    items : iterable
        the things to iterate over (image
        tuples, fixture paths, scenario dicts, ...).
    action : callable
        a function ``action(self, item)``
        that the generated test method calls with the captured item.
        ``self`` is the ``unittest.TestCase`` instance and may be
        used to issue assertions.
    id_func : callable, optional
        a function that turns one
        item into a short, human-readable string used as the test
        method name. Defaults to ``str``, which is fine for plain
        strings; pass ``lambda it: it[1]`` (or similar) for tuples
        and dicts.

    Examples
    --------
    >>> IMAGES = [
    ...     ('quay.io/keycloak/keycloak:25.0.6', 'v25'),
    ...     ('quay.io/keycloak/keycloak:26.6', 'v26'),
    ... ]
    >>>
    >>> def _check(test, image_pair):
    ...     image, version_tag = image_pair
    ...     with lib.lftest.run_container(image, ...) as container:
    ...         # ... run the executable, assert ...
    ...         pass
    >>>
    >>> class TestCheck(unittest.TestCase):
    ...     pass
    >>>
    >>> attach_each(TestCheck, IMAGES, _check, id_func=lambda it: it[1])
    """
    seen = set()
    for item in items:
        raw_id = id_func(item)
        method_name = 'test_' + re.sub(r'\W+', '_', str(raw_id)).strip('_')
        if method_name in seen:
            raise ValueError(
                f'attach_each: duplicate id "{raw_id}" '
                f'maps to method name "{method_name}"'
            )
        seen.add(method_name)

        def _make(captured_item):
            def _method(self):
                action(self, captured_item)

            return _method

        setattr(test_class, method_name, _make(item))


# Set by a runner that wants a fast pass without containers, see
# `tools/run-unit-tests --no-container`.
NO_CONTAINER_ENV = 'LFTEST_NO_CONTAINER'

# Set by a runner that cleans up after itself, see `tools/run-container-tests`.
# Every container started while it is set carries it as a label, so the runner
# can remove what this run started without touching a container that another run
# on the same host is using.
RUN_ID_ENV = 'LFTEST_RUN_ID'
RUN_ID_LABEL = 'ch.linuxfabrik.lftest.run'


def attach_tests(test_class, tests, plugin_attr='check'):
    """
    Attach one ``test_<id>`` method per testcase to a ``unittest.TestCase`` subclass.

    Every entry in the TESTS list shows up as an individual test in the unittest
    discovery output instead of being collapsed into a single ``test`` method with
    sub-tests.

    The naive approach is:

    .. code-block:: python

        class TestCheck(unittest.TestCase):
            def test(self):
                for t in TESTS:
                    with self.subTest(id=t['id']):
                        lib.lftest.run(self, self.check, t)

    That works, but unittest counts the whole loop as **one** test, so
    the user sees ``Ran 1 test`` regardless of how many fixtures the
    file actually exercises. Failures still surface (sub-tests print
    their `id`), but the test count is misleading and `./run -v` does
    not list each scenario. ``attach_tests()`` materialises one real
    test method per testcase so the count is accurate and verbose
    output names every scenario.

    Parameters
    ----------
    test_class : type
        a ``unittest.TestCase`` subclass with a
        ``check`` (or other ``plugin_attr``-named) attribute pointing at
        the executable under test.
    tests : list[dict]
        a TESTS list of testcase dicts, each
        shaped as ``run()`` expects, with a unique ``id`` field.
    plugin_attr : str, optional
        the attribute name on
        ``test_class`` that holds the path of the executable. Defaults to
        ``'check'``.

    Examples
    --------
    >>> class TestCheck(unittest.TestCase):
    ...     check = '../my-script'
    >>> attach_tests(TestCheck, TESTS)
    >>>
    >>> if __name__ == '__main__':
    ...     unittest.main()

    The resulting class has a ``test_<sanitised id>`` method per
    entry in ``TESTS``. Running ``./run -v`` then lists every test
    by name and ``./run`` reports the real test count.
    """
    seen = set()
    for testcase in tests:
        raw_id = testcase['id']
        method_name = 'test_' + re.sub(r'\W+', '_', raw_id).strip('_')
        if method_name in seen:
            raise ValueError(
                f'attach_tests: duplicate test id "{raw_id}" '
                f'maps to method name "{method_name}"'
            )
        seen.add(method_name)

        def _make(captured_testcase):
            def _method(self):
                run(self, getattr(self, plugin_attr), captured_testcase)

            return _method

        setattr(test_class, method_name, _make(testcase))


def _container_runtime_problem():
    """Say why a container may not or cannot be started, or `None` if it can."""
    if os.environ.get(NO_CONTAINER_ENV):
        return f'{NO_CONTAINER_ENV} is set'
    try:
        import testcontainers  # noqa: F401
    except ImportError:
        return 'testcontainers is not installed; run `pip install testcontainers`'
    return None


def container_runtime_available():
    """Say whether a test may and can start a container.

    For a `setUpModule()` that prepares containers for the tests that need
    them: it must return quietly rather than skip, because skipping there
    takes the whole file with it, including the tests that need no container.
    A single test asks with :func:`require_container_runtime` instead.
    """
    return _container_runtime_problem() is None


def _fixtures_dir():
    """Return the resolved `unit-test/` directory next to the calling script, or None.

    The directory is anchored to the script's own location (`sys.argv[0]`), not the
    current working directory, which an attacker controls. A symlinked anchor is
    refused: on a host where the script's directory is (mis)configured writable by the
    low-privilege user, a `unit-test` symlink to e.g. /etc would otherwise lead out of
    the source tree. A real checkout always has unit-test/ as a plain directory. A
    deployed host usually has none at all.
    """
    fixtures_dir = os.path.join(
        os.path.dirname(os.path.realpath(sys.argv[0])), 'unit-test'
    )
    if os.path.islink(fixtures_dir) or not os.path.isdir(fixtures_dir):
        return None
    return os.path.realpath(fixtures_dir)


def fixture_root(path):
    """
    Accept a directory as a stand-in for `/` only inside the calling script's own
    `unit-test/` directory.

    Some consumers take a hidden parameter that prefixes the system paths they read
    (a `--config-root`), so the unit tests can point them at a fixture tree. Where the
    consumer runs as root, a caller could otherwise hand it a tree of their own, full
    of symlinks, and learn which files exist on the host or what they hold. On a
    deployed host there is no `unit-test/` directory, so the parameter has no effect
    there.

    Parameters
    ----------
    path : str
        The directory the caller named.

    Returns
    -------
    tuple
          - `(True, str)` with the resolved directory.
          - `(False, message)` if it does not lie inside `unit-test/`.

    Examples
    --------
    >>> success, root = fixture_root('/tmp/x')
    >>> success
    False
    """
    fixtures_dir = _fixtures_dir()
    if fixtures_dir is not None and path:
        candidate = os.path.realpath(path)
        within = candidate == fixtures_dir or candidate.startswith(
            fixtures_dir + os.sep
        )
        # a missing directory counts too: the tests use one for an empty host
        if within:
            return True, candidate
    return False, 'A configuration root is accepted only inside the unit tests.'


def in_test_process():
    """Return whether this process is a unit test rather than a monitoring plugin.

    A plugin imports this module for its `--test` fixtures and must not be given a
    test environment, so anything that changes how a plugin talks to the outside
    world asks here first. A test is recognised by `unittest`, which every
    `unit-test/run` imports before it reaches this module, and by the markers the
    runners put into the environment.
    """
    return (
        'unittest' in sys.modules
        or NO_CONTAINER_ENV in os.environ
        or RUN_ID_ENV in os.environ
    )


@contextlib.contextmanager
def network():
    """Yield a testcontainers `Network`, removed on exit.

    Used to wire a multi-container test together: start a backend (e.g. a
    database) and the application container on the same network, passing the
    network to :func:`run_container` via its `network` / `network_alias`
    arguments so the application can reach the backend by alias.

    Yields
    ------
    Network
        a created docker/podman network.

    Examples
    --------
    >>> with lib.lftest.network() as net:
    ...     with lib.lftest.run_container(
    ...         'docker.io/library/mariadb:11',
    ...         env={'MARIADB_ROOT_PASSWORD': 'linuxfabrik'},
    ...         network=net,
    ...         network_alias='db',
    ...         wait_log='ready for connections',
    ...     ):
    ...         pass
    """
    # see run_container()
    prepare_container_env(force=True)
    require_container_runtime()
    from testcontainers.core.network import Network

    net = Network()
    net.create()
    try:
        yield net
    finally:
        net.remove()


def prepare_container_env(force=False):
    """Point testcontainers at rootless podman, unless the caller said otherwise.

    testcontainers-python reads `DOCKER_HOST` and nothing else, so a host that
    runs podman rather than docker has to be told where its socket is. It also
    starts a reaper container (Ryuk) that waits for a published port, which never
    becomes reachable under rootless podman: the test then fails minutes later
    with `TimeoutError: container did not become running`, naming neither podman
    nor the reaper. Every context manager in this module stops what it started,
    so the reaper is not what keeps the host clean here.

    Called on import, so it takes effect however a test was started: through
    `tools/run-unit-tests` or by running `unit-test/run` directly. Values the
    caller already set are kept, which is how a docker host or a running reaper
    stays in charge. A helper that starts a container calls it again with `force`,
    so it does not depend on what the import saw.

    Outside a test process this does nothing, unless `force` says otherwise.
    `DOCKER_HOST` is read by the `docker` client as well, so a plugin that ends up
    with the podman socket in it reports `Cannot connect to the Docker daemon` on a
    host where docker is running fine.

    Parameters
    ----------
    force : bool, optional
        Prepare the environment even outside a test
        process, for a caller that starts a container itself.
    """
    if not force and not in_test_process():
        return
    if 'DOCKER_HOST' not in os.environ:
        if 'CONTAINER_HOST' in os.environ:
            os.environ['DOCKER_HOST'] = os.environ['CONTAINER_HOST']
        elif os.name != 'nt':
            # Windows has no rootless podman socket to point at (and no
            # `os.getuid()`); the container clients there find their named pipe on
            # their own.
            os.environ['DOCKER_HOST'] = (
                f'unix:///run/user/{os.getuid()}/podman/podman.sock'
            )
    os.environ.setdefault('TESTCONTAINERS_RYUK_DISABLED', 'true')


prepare_container_env()


def require_container_runtime():
    """Skip the calling test unless it may and can start a container.

    Raises `unittest.SkipTest` when `LFTEST_NO_CONTAINER` is set in the
    environment, or when testcontainers is not installed. A test that is not
    allowed to start a container, or has nothing to start it with, has not
    failed, and reporting it as an error buries the tests that did run.

    Call it before importing anything from testcontainers, so a test file that
    mixes container tests with ordinary ones stays importable either way, and
    a fast pass can run the ordinary tests beside them.
    """
    import unittest

    problem = _container_runtime_problem()
    if problem:
        raise unittest.SkipTest(problem)


def run(test_instance, plugin, testcase):
    """Run a single testcase against a script and assert the results.

    Designed to be used with unittest.TestCase.subTest() for declarative,
    data-driven test definitions. Each testcase is a dict describing what
    to run and what to expect.

    Parameters
    ----------
    test_instance : unittest.TestCase
        The test instance (self)
        for assertions.
    plugin : str
        Path to the executable under test.
    testcase : dict
        Test definition with keys:

        - `test` (`str`): --test parameter value,
          e.g. `'stdout/ok-healthy,,0'`.
        - `params` (`str`, optional): Additional parameters to pass.
          Default: `''`.
        - `assert-retc` (`int`, optional): Expected return code (STATE_OK,
          etc.). Omit it when the resulting state depends on something the
          testcase does not control, for example an end-of-life date that
          moves the verdict from OK to WARNING as the calendar advances.
        - `assert-in` (`list` of `str`, optional): Strings that must
          appear in stdout.
        - `assert-not-in` (`list` of `str`, optional): Strings that must
          not appear in stdout.
        - `assert-regex` (`str`, optional): Regex pattern that must match
          stdout.
        - `assert-stderr` (`str`, optional): Expected stderr content.
          Default: `''`.

    Examples
    --------
    >>> TESTS = [
    ...     {
    ...         'id': 'ok-all-healthy',
    ...         'test': 'stdout/ok-all-healthy,,0',
    ...         'assert-retc': STATE_OK,
    ...         'assert-in': ['Everything is ok.'],
    ...     },
    ...     {
    ...         'id': 'crit-threshold-exceeded',
    ...         'test': 'stdout/crit-threshold-exceeded,,0',
    ...         'params': '--critical 50',
    ...         'assert-retc': STATE_CRIT,
    ...         'assert-regex': r'90.0%.*\\[CRITICAL\\]',
    ...     },
    ... ]
    ...
    ...
    ... class TestCheck(unittest.TestCase):
    ...     check = '../my-script'
    ...
    ...     def test(self):
    ...         for t in TESTS:
    ...             with self.subTest(id=t['id']):
    ...                 lib.lftest.run(self, self.check, t)
    """
    # params come from the trusted testcase definition; tokenize them the way a
    # shell would so quoted multi-word values stay intact, then build the argv.
    params = testcase.get('params', '')
    # `shlex.split()`, except that on Windows a backslash separates path components
    # instead of escaping the next character, so a path in the params stays intact.
    lexer = shlex.shlex(params, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ''
    if os.name == 'nt':
        lexer.escape = ''
    cmd = [plugin, *lexer, f'--test={testcase["test"]}']
    # Windows does not start a script through its shebang (`CreateProcess` fails with
    # WinError 193), so a script is handed to the interpreter running the test, while
    # a compiled `.exe` is started as it is.
    if os.name == 'nt' and not plugin.lower().endswith('.exe'):
        cmd.insert(0, sys.executable)
    stdout, stderr, retc = base.coe(shell.shell_exec(cmd))

    # Optional like every other assertion here, so a testcase can cover what it does control
    # (the parsed output) without pinning a state it does not.
    if 'assert-retc' in testcase:
        test_instance.assertEqual(
            retc,
            testcase['assert-retc'],
            f'Expected retc {testcase["assert-retc"]}, got {retc}',
        )

    expected_stderr = testcase.get('assert-stderr', '')
    test_instance.assertEqual(stderr, expected_stderr)

    for text in testcase.get('assert-in', []):
        test_instance.assertIn(text, stdout)

    for text in testcase.get('assert-not-in', []):
        test_instance.assertNotIn(text, stdout)

    if 'assert-regex' in testcase:
        test_instance.assertRegex(stdout, testcase['assert-regex'])


@contextlib.contextmanager
def run_container(
    image,
    *,
    env=None,
    ports=None,
    command=None,
    wait_log=None,
    wait_log_timeout=120,
    network=None,
    network_alias=None,
    volumes=None,
):
    """Start a testcontainers-python managed container and yield it.

    A thin wrapper around `testcontainers.core.container.DockerContainer`
    that handles the boilerplate most Linuxfabrik container-based unit
    tests need: set env vars, expose a port, wait for a log marker,
    tear down on exit.

    Compatible with both Docker and rootless Podman. For Podman, the
    caller must export `DOCKER_HOST=unix:///run/user/$UID/podman/podman.sock`
    and disable the Ryuk cleanup container via
    `TESTCONTAINERS_RYUK_DISABLED=true` (Ryuk hangs on Podman).
    The helper itself is daemon-agnostic.

    Parameters
    ----------
    image : str
        The image reference to pull and run, e.g.
        `'quay.io/keycloak/keycloak:25.0.4'`.
    env : dict, optional
        Environment variables to pass into
        the container (e.g. `{'KEYCLOAK_ADMIN': 'admin'}`).
    ports : list of int, optional
        Container ports to
        expose to the host. Use `container.get_exposed_port(port)` to
        get the ephemeral host port after start.
    command : str, optional
        Command to run instead of the
        image's default ENTRYPOINT/CMD (e.g. `'start-dev'`).
    wait_log : str, optional
        Substring to wait for in the
        container's logs before yielding control. Most services write
        a "ready" marker line like "Listening on:" or "ready for
        connections". If `None`, the helper yields as soon as the
        container is running.
    wait_log_timeout : int, optional
        Maximum time to wait
        for the log marker, in seconds. Defaults to `120`.
    network : Network, optional
        A network from :func:`network`
        to attach the container to, so it can reach sibling containers by
        alias (multi-container tests).
    network_alias : str, optional
        Hostname this container is
        reachable under on `network` (e.g. `'db'`).
    volumes : list of tuple, optional
        `(host_path, container_path)` pairs to mount read-only, for a service
        that reads its configuration only from a file (e.g.
        `[('fixtures/config.yml', '/app/config.yml')]`). A relative host path
        is taken from the current directory. Each file or directory is copied
        into a temporary directory first and the copy is mounted, so SELinux
        relabels the copy and never the working tree (a relabelled tree locks
        out the next container).

    Yields
    ------
    DockerContainer
        The running container, with
        `get_container_host_ip()` / `get_exposed_port(port)` usable for
        building a host-side URL.

    Examples
    --------
    >>> with lib.lftest.run_container(
    ...     'quay.io/keycloak/keycloak:25.0.4',
    ...     env={'KEYCLOAK_ADMIN': 'admin', 'KEYCLOAK_ADMIN_PASSWORD': 'admin'},
    ...     ports=[8080],
    ...     command='start-dev',
    ...     wait_log='Listening on:',
    ... ) as container:
    ...     url = 'http://{}:{}'.format(
    ...         container.get_container_host_ip(),
    ...         container.get_exposed_port(8080),
    ...     )
    ...     # point the executable at this url
    """
    # A caller that starts a container needs the socket whatever this process
    # looks like, so this does not lean on the import-time guess.
    prepare_container_env(force=True)
    require_container_runtime()
    from datetime import timedelta

    from testcontainers.core.container import DockerContainer
    from testcontainers.core.wait_strategies import LogMessageWaitStrategy

    c = DockerContainer(image)
    run_id = os.environ.get(RUN_ID_ENV)
    if run_id:
        c.with_kwargs(labels={RUN_ID_LABEL: run_id})
    if env:
        for key, value in env.items():
            c.with_env(key, value)
    if ports:
        for port in ports:
            c.with_exposed_ports(port)
    if command:
        c.with_command(command)
    if network is not None:
        c.with_network(network)
        if network_alias:
            c.with_network_aliases(network_alias)
    if wait_log:
        c.waiting_for(
            LogMessageWaitStrategy(wait_log).with_startup_timeout(
                timedelta(seconds=wait_log_timeout)
            )
        )
    mount_dir = tempfile.mkdtemp(prefix='lftest-') if volumes else None
    try:
        for index, (host_path, container_path) in enumerate(volumes or []):
            copy = os.path.join(mount_dir, str(index))
            if os.path.isdir(host_path):
                shutil.copytree(host_path, copy)
            else:
                shutil.copy(host_path, copy)
            c.with_volume_mapping(copy, container_path, 'ro,Z')
        c.start()
        try:
            yield c
        finally:
            c.stop()
    finally:
        if mount_dir:
            shutil.rmtree(mount_dir, ignore_errors=True)


def _is_mariadb_image(image_ref):
    """Return True if the image reference looks like a MariaDB image
    (`mariadb`-named upstream or sclorg variant), False if it looks
    like an upstream MySQL image. Used to pick the right server
    binary (`mariadbd` vs `mysqld`) when the caller passes
    `extra_args`.
    """
    return 'mariadb' in image_ref.lower()


def _mysql_compatible_startup_command(image_ref, extra_args):
    """Pick the right startup command for a MySQL- or MariaDB-compatible
    image.

    - **Red Hat family via sclorg** (`quay.io/sclorg/mariadb-*` /
      `quay.io/sclorg/mysql-*`): sclorg's entrypoint binds only the
      unix socket by default, so the helper forces
      `run-mysqld --port=3306`. The same `run-mysqld` wrapper exists
      on both sclorg flavours.
    - **Upstream** (`docker.io/library/mariadb:*` /
      `docker.io/library/mysql:*`): the default `docker-entrypoint.sh`
      already enables TCP on 3306; the helper only overrides the
      command when `extra_args` are given, in which case it appends
      them to `mariadbd` (MariaDB) or `mysqld` (MySQL).
    """
    if 'sclorg/' in image_ref:
        cmd = 'run-mysqld --port=3306'
        if extra_args:
            cmd = f'{cmd} {extra_args}'
        return cmd
    if not extra_args:
        return None
    server_bin = 'mariadbd' if _is_mariadb_image(image_ref) else 'mysqld'
    return f'{server_bin} {extra_args}'


def _dockerfile_from_image(containerfile_path):
    """Return the image reference from the first `FROM` line of a
    Containerfile/Dockerfile, e.g. `quay.io/sclorg/mariadb-1108-c10s`
    or `docker.io/library/mysql:8.4`. Strips any `AS <alias>` suffix.
    """
    with open(containerfile_path, encoding='utf-8') as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped or stripped.startswith('#'):
                continue
            if stripped.upper().startswith('FROM '):
                # `FROM image[:tag][@digest] [AS alias]`
                ref = stripped.split(None, 1)[1].split(None, 1)[0]
                return ref
    raise RuntimeError(f'No FROM line found in {containerfile_path}')


@contextlib.contextmanager
def _run_mysql_compatible_resolved(image_ref, command, seed):
    """Run an already-resolved MySQL- or MariaDB-compatible image and
    yield `(container, defaults_file)` with the usual MYSQL_* env vars,
    TCP port 3306, a `port: 3306` log-wait and an optional seed SQL
    statement.

    The `defaults_file` is a temporary `[client]` `.cnf` deleted on
    context exit so a caller can invoke the executable with
    `--defaults-file=...` without manual tempfile bookkeeping.

    The `MYSQL_*` env var names work for both flavours: MariaDB
    upstream accepts them as aliases for `MARIADB_*`, and MySQL
    upstream uses them natively. The log marker `port: 3306` appears
    in both startup banners once the TCP listener is bound.
    """
    with run_container(
        image_ref,
        env={
            'MYSQL_ROOT_PASSWORD': 'test',  # nosec B105 - throwaway test container
            'MYSQL_USER': 'test',
            'MYSQL_PASSWORD': 'test',  # nosec B105 - throwaway test container
            'MYSQL_DATABASE': 'test',
        },
        ports=[3306],
        command=command,
        wait_log='port: 3306',
        wait_log_timeout=180,
    ) as container:
        # The MYSQL_USER account only gets ALL PRIVILEGES on MYSQL_DATABASE. The
        # plugins document `GRANT SELECT ON *.*` (they read information_schema and
        # mysql.*), and `db_mysql.check_privileges()` counts only grants on `*.*`.
        container.exec(
            [
                'sh',
                '-c',
                'if command -v mariadb >/dev/null 2>&1; then CLIENT=mariadb; '
                'else CLIENT=mysql; fi; '
                "SQL=\"GRANT SELECT ON *.* TO 'test'@'%'\"; "
                # sclorg images (CONTAINER_SCRIPTS_PATH is set) let root in on the
                # socket without a password and reject one, the others require it.
                # A rejected login counts as an aborted connection, so pick one.
                'if [ -n "$CONTAINER_SCRIPTS_PATH" ]; then '
                '"$CLIENT" -uroot -e "$SQL"; '
                'else "$CLIENT" -uroot -ptest -e "$SQL"; fi',
            ]
        )

        if seed:
            # MariaDB 11.x upstream dropped the `mysql` client symlink
            # in favour of `mariadb`; sclorg c10s ships both; MySQL
            # ships `mysql` only. Prefer `mariadb`, fall back to
            # `mysql` so all flavours work.
            container.exec(
                [
                    'sh',
                    '-c',
                    'if command -v mariadb >/dev/null 2>&1; then CLIENT=mariadb; '
                    'else CLIENT=mysql; fi; '
                    f'"$CLIENT" -utest -ptest test -e "{seed}"',
                ]
            )

        host = container.get_container_host_ip()
        port = container.get_exposed_port(3306)

        fd, defaults_file = tempfile.mkstemp(suffix='.cnf')
        try:
            with os.fdopen(fd, 'w') as f:
                f.write(
                    f'[client]\n'
                    f'host={host}\n'
                    f'port={port}\n'
                    f'user=test\n'
                    f'password=test\n'
                    f'database=test\n'
                )
            yield container, defaults_file
        finally:
            try:
                os.unlink(defaults_file)
            except OSError:
                pass


@contextlib.contextmanager
def run_mysql_compatible(image, *, extra_args=None, seed=None):
    """Start a MySQL- or MariaDB-compatible container and yield
    `(container, defaults_file)`.

    Thin convenience wrapper around :func:`run_container` for a
    consumer testing against MySQL or MariaDB. Hides the image-family
    boilerplate (env vars, TCP port exposure, start command, log
    marker to wait on) and writes a temporary `[client]` `.cnf` file
    pointing at the exposed host port so the caller can run its
    executable with `--defaults-file=...` without manual tempfile
    management.

    For the canonical convention (one Containerfile per LTS release under
    the consumer's own `unit-test/containerfiles/`), prefer
    :func:`run_mysql_compatible_from_containerfile`. This entry point
    is kept for the legacy path that hard-codes an image reference.

    Supports four image families:

    - **Red Hat family via sclorg** MariaDB (`quay.io/sclorg/mariadb-*`)
    - **Red Hat family via sclorg** MySQL (`quay.io/sclorg/mysql-*`)
    - **Upstream MariaDB** (`docker.io/library/mariadb:*`)
    - **Upstream MySQL** (`docker.io/library/mysql:*`)

    See :func:`_mysql_compatible_startup_command` for the
    family-specific differences.

    Parameters
    ----------
    image : str
        image reference.
    extra_args : str, optional
        Extra server flags appended to
        the startup command (`mariadbd` on MariaDB, `mysqld` on MySQL,
        and to the sclorg `run-mysqld` wrapper otherwise).
    seed : str, optional
        SQL statement executed once via
        `container.exec` right after the container is ready. Used to
        seed happy-path state (e.g. creating an empty InnoDB table so
        storage-engine checks see the engine "in use").

    Yields
    ------
    tuple (DockerContainer, str)
        - The running container.
        - Absolute path to a temporary `[client]` `.cnf` file deleted
          when the context manager exits.
    """
    command = _mysql_compatible_startup_command(image, extra_args)
    with _run_mysql_compatible_resolved(image, command, seed) as result:
        yield result


@contextlib.contextmanager
def run_mysql_compatible_from_containerfile(
    containerfile_path,
    *,
    extra_args=None,
    seed=None,
):
    """Build a MySQL- or MariaDB-compatible image from a consumer's own
    Containerfile, start it and yield `(container, defaults_file)`
    exactly like :func:`run_mysql_compatible`.

    The canonical layout places one Containerfile per LTS release under
    the consumer's `unit-test/containerfiles/` (e.g. `mariadb-v118`,
    `mariadb-v1011`, `mysql-v80`, `mysql-v84`). Each file is typically
    a one-liner (`FROM <upstream-or-sclorg-image>`) but can be extended
    with consumer-specific layers if a test needs custom server config
    or pre-seeded state.

    The DBMS family (MariaDB vs MySQL; sclorg vs upstream) is detected
    from the Containerfile's `FROM` line so the right startup command
    is used. The built image is tagged `lfmp-mysql-<filename>` and
    kept around (`clean_up=False`) so subsequent runs reuse the cached
    layers.

    Parameters
    ----------
    containerfile_path : str
        Path to the Containerfile, e.g.
        `os.path.join(HERE, 'containerfiles', 'mariadb-v118')`.
    extra_args : str, optional
        same as :func:`run_mysql_compatible`.
    seed : str, optional
        same as :func:`run_mysql_compatible`.

    Yields
    ------
    tuple (DockerContainer, str)
        same as
        :func:`run_mysql_compatible`.

    Examples
    --------
    >>> with lib.lftest.run_mysql_compatible_from_containerfile(
    ...     os.path.join(HERE, 'containerfiles', 'mysql-v84'),
    ... ) as (container, defaults_file):
    ...     result = subprocess.run(
    ...         ['python3', '../mysql-traffic', f'--defaults-file={defaults_file}'],
    ...         capture_output=True,
    ...         text=True,
    ...     )
    """
    require_container_runtime()
    from testcontainers.core.image import DockerImage

    abspath = os.path.abspath(containerfile_path)
    from_image = _dockerfile_from_image(abspath)
    command = _mysql_compatible_startup_command(from_image, extra_args)

    build_dir = os.path.dirname(abspath)
    dockerfile_name = os.path.basename(abspath)
    tag = f'lfmp-mysql-{dockerfile_name}'.lower().replace('_', '-')

    # No parenthesized context managers: they are Python 3.10+ syntax and break
    # parsing on RHEL 8's default Python 3.6. Use an ExitStack so the module
    # stays importable on the oldest interpreters a consumer runs on.
    with contextlib.ExitStack() as stack:
        image = stack.enter_context(
            DockerImage(
                path=build_dir,
                dockerfile_path=dockerfile_name,
                tag=tag,
                clean_up=False,
            )
        )
        result = stack.enter_context(
            _run_mysql_compatible_resolved(
                str(image.tag),
                command,
                seed,
            )
        )
        yield result


# Back-compat aliases for one release. Out-of-tree callers can
# migrate to the new names at their own pace; in-tree callers are
# being migrated in the same release that introduces the rename.
run_mariadb = run_mysql_compatible
run_mariadb_from_containerfile = run_mysql_compatible_from_containerfile


def shift_fixture(name, change, source='stdout'):
    """
    Write a changed copy of a fixture for this run and return where it is.

    A fixture whose verdict depends on how far its dates are from today goes stale
    the day after its capture. Such a fixture is copied per run, with `change`
    moving its dates to the moment of the run, so the expected state holds on any
    day. The copy lives in `shifted-<pid>/` next to the calling `run` script: below
    `unit-test/`, the only place `--test` reads from, and in a directory of this
    process, so parallel runs do not delete each other's files. The directory is
    removed when the process ends.

    Parameters
    ----------
    name : str
        File name of the fixture.
    change : callable
        Gets the text of the fixture and returns the text of the copy.
    source : str, optional
        Directory of the fixture, relative to the calling script.
        Defaults to `'stdout'`.

    Returns
    -------
    str
        Path of the copy relative to the calling script, e.g.
        `'shifted-4711/snapshots'`, for the `test` key of a test case.

    Examples
    --------
    >>> stamp = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(time.time() - 1800))
    >>> shifted = shift_fixture(
    ...     'snapshots',
    ...     lambda text: re.sub('"time":"[^"]+"', f'"time":"{stamp}"', text),
    ... )
    >>> TESTS = [{'id': 'ok-recent-snapshot', 'test': f'{shifted},,0'}]
    """
    here = os.path.dirname(os.path.realpath(sys.argv[0]))
    directory = f'shifted-{os.getpid()}'
    target = os.path.join(here, directory)
    if not os.path.isdir(target):
        os.makedirs(target)
        atexit.register(shutil.rmtree, target, ignore_errors=True)
    with open(os.path.join(here, source, name), encoding='utf-8') as f:
        content = f.read()
    with open(os.path.join(target, name), 'w', encoding='utf-8') as f:
        f.write(change(content))
    return f'{directory}/{name}'


def _read_fixture(value):
    """
    Resolve a `--test` channel value to fixture content, confined to the calling
    script's own `unit-test/` directory.

    The unit-test harness passes fixture paths relative to that `unit-test/`
    directory (for example `stdout/ok`) and invokes the script as an
    unprivileged user from within it. To keep that working while preventing
    `--test` from reading arbitrary files where the script runs as root (for
    example through a sudoers allowlist), the read is confined to
    `<script_dir>/unit-test/`. The directory is anchored to the script's own
    location (`sys.argv[0]`), not the current working directory, which an
    attacker controls. On a deployed host the script usually lives in a flat
    directory with no `unit-test/` sibling, so nothing there resolves to a
    readable fixture and the value is returned verbatim. This closes the
    arbitrary root file read reported in GHSA-rh9c-rqvg-f7pr.

    A value that does not resolve to a contained fixture file (an absolute path,
    a `..` escape, or an inline literal test string) is returned unchanged.
    """
    if not value:
        return value
    # Symlinks *below* the anchor are caught by the realpath containment check
    # below, because they resolve to a path outside fixtures_dir.
    fixtures_dir = _fixtures_dir()
    if fixtures_dir is None:
        return value
    candidate = os.path.realpath(os.path.join(fixtures_dir, value))
    if candidate == fixtures_dir or candidate.startswith(fixtures_dir + os.sep):
        if os.path.isfile(candidate):
            # Confined again on the handle that is read: a directory below the anchor
            # swapped for a symlink after the check above must not redirect the read.
            success, content = disk.read_file(
                candidate, allowed_roots=[fixtures_dir], nofollow=True
            )
            # a refused read stays the value it was, never the refusal as content
            if success:
                value = content
    return value


def test(args):
    """
    Returns the content of two files and the provided return code. The first file represents STDOUT,
    and the second represents STDERR. This function is useful for enabling unit tests.

    Only the STDOUT entry is required. STDERR and the return code default to
    the empty string and 0, so callers can pass `--test=path/to/stdout`
    without trailing commas.

    Parameters
    ----------
    args : list
        A list containing:

        - The path to the file representing STDOUT or the string to be used as STDOUT.
        - Optional: the path to the file representing STDERR or the string to be used
          as STDERR. Defaults to the empty string if not provided.
        - Optional: the return code (integer or string). Defaults to 0 if not provided.

    Returns
    -------
    tuple
        - **stdout** (`str`): The content of the first file or the provided STDOUT string.
        - **stderr** (`str`): The content of the second file or the provided STDERR string.
        - **retc** (`int`): The return code, either from the provided value or defaulted to 0.

    Examples
    --------
    >>> test(['path/to/stdout.txt', 'path/to/stderr.txt', 128])
    ('This is stdout content', 'This is stderr content', 128)
    >>> test(['path/to/stdout.txt'])
    ('This is stdout content', '', 0)
    """
    stdout = args[0] if len(args) > 0 else ''
    stderr = args[1] if len(args) > 1 else ''
    retc = int(args[2]) if len(args) > 2 and args[2] != '' else 0

    stdout = _read_fixture(stdout)
    stderr = _read_fixture(stderr)

    return stdout, stderr, retc


def test_http_response(args, path=None):
    """
    Read one `--test` fixture pair and return it shaped like an extended `url.fetch()`.

    A consumer that checks what a server discloses needs the response headers, the body
    and the status side by side, and needs them for more than one request per run. Two
    fixtures carry that: `<path>-header` holds the response headers, one `name: value`
    per line, and `<path>-body` the body. The status comes from the return-code slot of
    the `--test` argument, which is what lets an error page be tested without a server
    that produces one.

    Parameters
    ----------
    args : list
        The `--test` argument as `lib.args.csv` parsed it. It is not modified, so the
        caller's own value keeps pointing at the base path and stays usable for the next
        request.
    path : str, optional
        The base path of the fixture pair, without the `-header` and `-body` suffix.
        Typically the base path with a request-specific part, for example
        `stdout/stock-error`. Defaults to the fixture `args` already names.

    Returns
    -------
    dict
        `response`, `response_header` and `status_code`, the keys an extended
        `url.fetch()` fills, with the status as the integer `fetch()` also returns, or None
        where the header fixture does not exist.

    Notes
    -----
    - A missing header fixture is data, not a mistake: it stands for a request that did
      not answer at all, which is a case worth testing. A missing body fixture yields an
      empty body, for a response that carries none.
    - Header field names arrive lower-cased, because HTTP field names are
      case-insensitive and `url.fetch()` hands them over that way. A fixture written with
      any other capitalisation therefore reaches the consumer as the real thing would.
    - The fixture paths are resolved by `test()` and are never checked against the file
      system, so a consumer run from a different working directory sees the same result.

    Examples
    --------
    >>> test_http_response(['stdout/stock', '', '404'], 'stdout/stock-error')
    {'response': '<html>...', 'response_header': {'server': 'Apache/2.4.62'},
     'status_code': 404}
    """
    args = list(args)
    if path is not None:
        args[0] = path
    base_path = args[0]

    header_args = list(args)
    header_args[0] = f'{base_path}-header'
    raw_header, _stderr, status_code = test(header_args)
    if raw_header == header_args[0]:
        return None

    response_header = {}
    for line in raw_header.splitlines():
        if ':' not in line:
            continue
        key, _, value = line.partition(':')
        response_header[key.strip().lower()] = value.strip()

    body = test_text(args, f'{base_path}-body', missing_ok=True)
    return {
        'response': body if body is not None else '',
        'response_header': response_header,
        'status_code': status_code,
    }


def test_json(args, path=None):
    """
    Read one `--test` fixture and return the JSON document it holds.

    A consumer that queries several endpoints in one run needs one fixture per endpoint,
    named after the base path its `--test` argument carries. This resolves such a fixture
    and parses it, so the consumer does not have to spell out the same read, the same
    "fixture not found" and the same "not valid JSON" handling for every endpoint.

    Parameters
    ----------
    args : list
        The `--test` argument as `lib.args.csv` parsed it. It is not modified, so the
        caller's own value keeps pointing at the base path and stays usable for the next
        fixture.
    path : str, optional
        The fixture to read instead of the one in `args`. Typically the base path with an
        endpoint-specific suffix, for example `stdout/two-nodes-capacity`. Defaults to the
        fixture `args` already names.

    Returns
    -------
    any
        The parsed JSON document.

    Notes
    -----
    - Aborts the calling process (UNKNOWN) when the fixture does not exist or does not
      hold valid JSON. Both are developer errors in a test fixture, and a clear message
      beats the traceback `json.loads()` would raise.
    - A missing fixture is recognised by `test()` handing the path back unchanged, which
      is what it does for anything that does not resolve to a contained fixture file. The
      path is deliberately not checked against the file system here: fixtures are anchored
      to the consumer's own `unit-test/` directory, not to the current working directory.

    Examples
    --------
    >>> test_json(['stdout/two-nodes'], 'stdout/two-nodes-capacity')
    {'data': {...}, 'result': {'code': 0}}
    """
    args = list(args)
    if path is not None:
        args[0] = path
    wanted = args[0]

    stdout, _stderr, _retc = test(args)
    if stdout == wanted:
        base.cu(f'Test fixture not found: "{wanted}".')
    try:
        return json.loads(stdout)
    except ValueError as e:
        base.cu(f'Test fixture "{wanted}" does not hold valid JSON: {e}')
        return None


def test_text(args, path=None, missing_ok=False):
    """
    Read one `--test` fixture and return the text it holds.

    The text counterpart of `test_json()`, for a consumer whose data source answers in
    plain text rather than JSON. A consumer that runs a command several times in one
    pass needs one fixture per run, named after the base path its `--test` argument
    carries, so this resolves such a fixture and reports a missing one the same way for
    everybody instead of leaving each consumer to spell out its own read.

    Parameters
    ----------
    args : list
        The `--test` argument as `lib.args.csv` parsed it. It is not modified, so the
        caller's own value keeps pointing at the base path and stays usable for the next
        fixture.
    path : str, optional
        The fixture to read instead of the one in `args`. Typically the base path with a
        run-specific suffix, for example `stdout/all-ok-second-pass`. Defaults to the
        fixture `args` already names.
    missing_ok : bool, optional
        Return None instead of aborting when the fixture does not exist. For a consumer to
        which a missing fixture is data rather than a mistake: where the fixture stands for
        a file that is absent on the system under test, "not there" is the case being
        tested. Defaults to False.

    Returns
    -------
    str
        The content of the fixture, or None where `missing_ok` is set and it does
        not exist.

    Notes
    -----
    - Aborts the calling process (UNKNOWN) when the fixture does not exist and
      `missing_ok` is not set. That is a developer error in a test fixture, and a clear
      message beats a run that silently parses the path itself as if it were data.
    - A missing fixture is recognised by `test()` handing the path back unchanged, which
      is what it does for anything that does not resolve to a contained fixture file. The
      path is deliberately not checked against the file system here: fixtures are anchored
      to the consumer's own `unit-test/` directory, not to the current working directory.
    - An empty fixture is a valid one. It stands for a command that produced no output,
      which is a case worth testing.

    Examples
    --------
    >>> test_text(['stdout/all-ok'], 'stdout/all-ok-second-pass')
    'Checking disk: OK\\n'
    """
    args = list(args)
    if path is not None:
        args[0] = path
    wanted = args[0]

    stdout, _stderr, _retc = test(args)
    if stdout == wanted:
        if missing_ok:
            return None
        base.cu(f'Test fixture not found: "{wanted}".')
    return stdout
