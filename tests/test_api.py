from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from control.api import Config, LaunchD, Service, SystemD, parse_systemd_version
from control.models import ConfigModel, ServiceModel


def make_service(env: dict[str, str] | None = None) -> Service:
    model = ConfigModel(
        name="test",
        version="https://github.com/mo22/control",
        services={
            "demo": ServiceModel(
                shell="echo ok",
                type="daemon",
                env=env or {},
            )
        },
    )
    config = Config(model, "/tmp/control.yaml")
    service = config.get_service("demo")
    assert service is not None
    return service


class ServiceEnvTests(unittest.TestCase):
    def test_process_env_uses_default_path_when_service_has_no_path(self):
        service = make_service({"LOG_LEVEL": "info"})

        env = service.process_env(
            {"PATH": "/usr/bin", "HOME": "/Users/test"},
            {"PATH": "/usr/local/bin:/usr/bin:/bin"},
        )

        self.assertEqual(env["PATH"], "/usr/bin")
        self.assertEqual(env["HOME"], "/Users/test")
        self.assertEqual(env["LOG_LEVEL"], "info")

    def test_process_env_can_reference_user_env(self):
        service = make_service(
            {
                "PATH": "{user.PATH}:/opt/custom/bin",
                "TOKEN": "{user.CONTROL_TEST_TOKEN}",
            }
        )

        env = service.process_env(
            {"PATH": "/usr/bin:/bin"},
            {"PATH": "/usr/local/bin:/usr/bin:/bin"},
            {"PATH": "/user/bin", "CONTROL_TEST_TOKEN": "secret"},
        )

        self.assertEqual(env["PATH"], "/user/bin:/opt/custom/bin")
        self.assertEqual(env["TOKEN"], "secret")

    def test_process_env_can_reference_system_env(self):
        service = make_service({"PATH": "{sys.PATH}:/opt/custom/bin"})

        env = service.process_env(
            {"PATH": "/user/bin"},
            {"PATH": "/usr/local/bin:/usr/bin:/bin"},
        )

        self.assertEqual(env["PATH"], "/usr/local/bin:/usr/bin:/bin:/opt/custom/bin")

    def test_process_env_leaves_unscoped_placeholders_literal(self):
        service = make_service({"PATH": "$PATH:{PATH}:${PATH:-fallback}:${}"})

        env = service.process_env(
            {"PATH": "/usr/bin"},
            {"PATH": "/usr/local/bin:/usr/bin:/bin"},
        )

        self.assertEqual(env["PATH"], "$PATH:{PATH}:${PATH:-fallback}:${}")

    def test_process_env_raises_when_user_env_is_missing(self):
        service = make_service({"TOKEN": "{user.CONTROL_TEST_TOKEN}"})

        with self.assertRaisesRegex(KeyError, "user.CONTROL_TEST_TOKEN"):
            service.process_env(
                {"PATH": "/usr/bin"},
                {"PATH": "/usr/local/bin:/usr/bin:/bin"},
                {},
            )

    def test_process_env_raises_on_unknown_source_namespace(self):
        service = make_service({"TOKEN": "{env.CONTROL_TEST_TOKEN}"})

        with self.assertRaisesRegex(KeyError, "env.CONTROL_TEST_TOKEN"):
            service.process_env(
                {"PATH": "/usr/bin"},
                {"PATH": "/usr/local/bin:/usr/bin:/bin"},
            )

    def test_process_env_raises_when_system_env_is_missing(self):
        service = make_service({"HOME": "{sys.HOME}"})

        with self.assertRaisesRegex(KeyError, "sys.HOME"):
            service.process_env(
                {"PATH": "/usr/bin"},
                {"PATH": "/usr/local/bin:/usr/bin:/bin"},
            )

    def test_config_env_substitution_leaves_process_env_refs_quietly(self):
        config = ConfigModel(
            name="test",
            version="https://github.com/mo22/control",
            services={
                "demo": ServiceModel(
                    shell="echo ok",
                    type="daemon",
                    env={"TOKEN": "{user.CONTROL_TEST_TOKEN}"},
                )
            },
        )
        output = StringIO()

        with redirect_stdout(output):
            config.apply_env_substitution()

        self.assertEqual(output.getvalue(), "")
        self.assertEqual(
            config.services["demo"].env["TOKEN"],
            "{user.CONTROL_TEST_TOKEN}",
        )

    def test_systemd_template_expands_user_path_reference(self):
        service = make_service({"PATH": "{user.PATH}:/opt/custom/bin"})
        backend = SystemD()
        backend.systemd_version = lambda: 245

        with patch.dict("os.environ", {"PATH": "/usr/bin:/bin"}):
            template = backend.service_template(service)

        self.assertIn("Environment=PATH=/usr/bin:/bin:/opt/custom/bin\n", template)
        self.assertNotIn("{user.PATH}", template)

    def test_launchd_plist_expands_system_path_reference(self):
        service = make_service({"PATH": "{sys.PATH}:/opt/custom/bin"})
        backend = object.__new__(LaunchD)
        backend._detect_path = lambda: "/usr/bin:/bin"

        def get_log_files(service: Service) -> tuple[Path, Path]:
            self.assertEqual(service.name, "demo")
            return Path("/tmp/stdout"), Path("/tmp/stderr")

        backend._get_log_files = get_log_files

        plist = backend._generate_plist(service)

        self.assertEqual(
            plist["EnvironmentVariables"]["PATH"],
            "/usr/local/bin:/usr/bin:/bin:/opt/custom/bin",
        )


def make_service_with(**overrides) -> Service:
    model = ConfigModel(
        name="test",
        version="https://github.com/mo22/control",
        services={
            "demo": ServiceModel(shell="echo ok", type="daemon", **overrides)
        },
    )
    config = Config(model, "/tmp/control.yaml")
    service = config.get_service("demo")
    assert service is not None
    return service


class SystemdVersionTests(unittest.TestCase):
    def test_parses_distribution_version_strings(self):
        for first_line, expected in [
            ("systemd 245 (245.4-4ubuntu3.24)", 245),
            ("systemd 255 (255.4-1ubuntu8.19)", 255),
            ("systemd 257 (257.4-1ubuntu3)", 257),
            ("systemd 259 (259.9-0ubuntu0.1)", 259),
            ("systemd 256.4 (256.4-1)", 256),
            ("systemd 258~rc1 (258~rc1-1)", 258),
            ("systemd 237", 237),
        ]:
            with self.subTest(first_line=first_line):
                output = f"{first_line}\n+PAM +AUDIT +SELINUX\n"
                self.assertEqual(parse_systemd_version(output), expected)

    def test_rejects_unexpected_output(self):
        for output in ["", "systemd\n", "System has not been booted with systemd 257\n"]:
            with self.subTest(output=output), self.assertRaises(ValueError):
                parse_systemd_version(output)

    def test_asks_systemctl_because_systemd_may_not_be_on_path(self):
        with patch(
            "control.api.subprocess.check_output",
            return_value=b"systemd 259 (259.9-0ubuntu0.1)\n+PAM\n",
        ) as check_output:
            self.assertEqual(SystemD().systemd_version(), 259)
        self.assertEqual(check_output.call_args.args[0], ["systemctl", "--version"])


class StopTimeoutTests(unittest.TestCase):
    def _plist(self, service: Service) -> dict:
        backend = object.__new__(LaunchD)
        backend._detect_path = lambda: "/usr/bin:/bin"
        backend._get_log_files = lambda service: (Path("/tmp/stdout"), Path("/tmp/stderr"))
        return backend._generate_plist(service)

    def _systemd(self, service: Service) -> str:
        backend = SystemD()
        backend.systemd_version = lambda: 245
        return backend.service_template(service)

    def test_stop_timeout_defaults_to_30(self):
        self.assertEqual(make_service().stop_timeout, 30)

    def test_stop_timeout_reads_explicit_value(self):
        self.assertEqual(make_service_with(stop_timeout=90).stop_timeout, 90)

    def test_plist_sets_default_exit_timeout(self):
        self.assertEqual(self._plist(make_service())["ExitTimeOut"], 30)

    def test_plist_sets_configured_exit_timeout(self):
        plist = self._plist(make_service_with(stop_timeout=90))
        self.assertEqual(plist["ExitTimeOut"], 90)

    def test_systemd_uses_default_timeout_stop_sec(self):
        self.assertIn("TimeoutStopSec=30\n", self._systemd(make_service()))

    def test_systemd_uses_configured_timeout_stop_sec(self):
        template = self._systemd(make_service_with(stop_timeout=90))
        self.assertIn("TimeoutStopSec=90\n", template)


class ProcessTypeTests(unittest.TestCase):
    def _process_type(self, **fields) -> str:
        model = ConfigModel(
            name="test",
            version="https://github.com/mo22/control",
            services={"demo": ServiceModel(shell="echo ok", **fields)},
        )
        service = Config(model, "/tmp/control.yaml").get_service("demo")
        assert service is not None
        backend = object.__new__(LaunchD)
        backend._detect_path = lambda: "/usr/bin:/bin"
        backend._get_log_files = lambda service: (Path("/tmp/stdout"), Path("/tmp/stderr"))
        return backend._generate_plist(service)["ProcessType"]

    def test_default_follows_service_type(self):
        self.assertEqual(self._process_type(type="daemon"), "Standard")
        self.assertEqual(self._process_type(type="periodic", interval="5m"), "Background")
        self.assertEqual(self._process_type(type="cron", cron="0 3 * * *"), "Background")

    def test_explicit_value_overrides_default(self):
        self.assertEqual(self._process_type(type="daemon", process_type="background"), "Background")
        self.assertEqual(
            self._process_type(type="cron", cron="0 3 * * *", process_type="interactive"), "Interactive"
        )


class ExecutableArgsTests(unittest.TestCase):
    def test_explicit_symlink_path_stays_unresolved(self):
        target = shutil.which("true")
        self.assertIsNotNone(target)
        assert target is not None

        with TemporaryDirectory() as tmpdir:
            link = Path(tmpdir) / "truth"
            os.symlink(target, link)

            args = ServiceModel(cmd=str(link)).to_executable_args()
            self.assertEqual(args[0], str(link))
            self.assertNotEqual(args[0], os.path.realpath(args[0]))

    def test_bare_command_resolves_on_path_without_following_symlink(self):
        target = shutil.which("true")
        self.assertIsNotNone(target)
        assert target is not None

        with TemporaryDirectory() as tmpdir:
            link = Path(tmpdir) / "control-test-true"
            os.symlink(target, link)

            with patch.dict("os.environ", {"PATH": tmpdir}):
                args = ServiceModel(cmd=link.name).to_executable_args()

            self.assertEqual(args[0], str(link))

    def test_relative_run_path_keeps_venv_interpreter_symlink(self):
        """A ``run:`` command pointing into a virtualenv must stay in the venv.

        ``.venv/bin/python`` is a symlink to the base interpreter, and CPython
        finds ``pyvenv.cfg`` from the invocation path rather than the resolved
        one. Dereferencing the symlink therefore starts Python *outside* the
        virtualenv and every venv-installed import fails. The resolved target is
        also version-stamped, so it would break again on a patch upgrade.
        Regression test for control 0.4/0.5, which used ``os.path.realpath``
        here (fixed in 0.6).
        """
        target = shutil.which("true")
        self.assertIsNotNone(target)
        assert target is not None

        with TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            versioned_bin = base / "runtime" / "cpython-3.14.3" / "bin"
            versioned_bin.mkdir(parents=True)
            interpreter = versioned_bin / "python3.14"
            shutil.copy(target, interpreter)

            venv_bin = base / ".venv" / "bin"
            venv_bin.mkdir(parents=True)
            os.symlink(interpreter, venv_bin / "python")

            args = ServiceModel(
                run=".venv/bin/python scripts/git-pull.py"
            ).to_executable_args(str(base))

            self.assertEqual(args[0], str(venv_bin / "python"))
            self.assertEqual(args[1], "scripts/git-pull.py")
            self.assertNotIn("cpython-3.14.3", args[0])
            self.assertNotEqual(args[0], os.path.realpath(args[0]))


class LaunchDStartStopTests(unittest.TestCase):
    def make_backend(self, tmpdir: str) -> LaunchD:
        backend = object.__new__(LaunchD)
        backend.launchd_dir = Path(tmpdir)
        backend.log_dir = Path(tmpdir)
        return backend

    def test_stop_unloads_keepalive_daemon_and_leaves_it_not_started(self):
        service = make_service()

        with TemporaryDirectory() as tmpdir:
            backend = self.make_backend(tmpdir)
            plist_path = backend._get_plist_path(service)
            plist_path.write_text("")
            label = backend._get_label(service)
            state = {"loaded": True, "pid": 1234}
            calls = []

            def run(args, **_kwargs):
                calls.append(args)
                if args == ["launchctl", "list"]:
                    stdout = f"{state['pid']}\t0\t{label}\n" if state["loaded"] else ""
                    return subprocess.CompletedProcess(
                        args, 0, stdout=stdout, stderr=""
                    )
                if args == ["launchctl", "unload", str(plist_path)]:
                    state["loaded"] = False
                    state["pid"] = None
                    return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
                raise AssertionError(f"unexpected subprocess call: {args}")

            with (
                patch("control.api.subprocess.run", side_effect=run),
                patch.object(
                    backend,
                    "_pid_alive",
                    side_effect=lambda pid: state["pid"] == pid,
                ),
            ):
                backend.stop(service)
                self.assertFalse(backend.is_started(service))

            self.assertFalse(state["loaded"])
            self.assertNotIn(["launchctl", "stop", label], calls)
            self.assertIn(["launchctl", "unload", str(plist_path)], calls)

    def test_stop_errors_if_launchd_relaunches_the_job(self):
        service = make_service()

        with TemporaryDirectory() as tmpdir:
            backend = self.make_backend(tmpdir)
            plist_path = backend._get_plist_path(service)
            plist_path.write_text("")
            label = backend._get_label(service)
            state = {"loaded": True, "pid": 1234}

            def run(args, **_kwargs):
                if args == ["launchctl", "list"]:
                    stdout = f"{state['pid']}\t0\t{label}\n" if state["loaded"] else ""
                    return subprocess.CompletedProcess(
                        args, 0, stdout=stdout, stderr=""
                    )
                if args == ["launchctl", "unload", str(plist_path)]:
                    state["pid"] = 5678
                    return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
                raise AssertionError(f"unexpected subprocess call: {args}")

            with (
                patch("control.api.subprocess.run", side_effect=run),
                patch.object(
                    backend,
                    "_pid_alive",
                    side_effect=lambda pid: state["pid"] == pid,
                ),
                self.assertRaisesRegex(RuntimeError, "still loaded"),
            ):
                backend.stop(service)

    def test_start_loads_unloaded_service_before_starting_it(self):
        service = make_service()

        with TemporaryDirectory() as tmpdir:
            backend = self.make_backend(tmpdir)
            plist_path = backend._get_plist_path(service)
            plist_path.write_text("")
            label = backend._get_label(service)
            state = {"loaded": False, "pid": None}
            calls = []

            def run(args, **_kwargs):
                calls.append(args)
                if args == ["launchctl", "list"]:
                    stdout = ""
                    if state["loaded"]:
                        pid = state["pid"] if state["pid"] is not None else "-"
                        stdout = f"{pid}\t0\t{label}\n"
                    return subprocess.CompletedProcess(
                        args, 0, stdout=stdout, stderr=""
                    )
                if args == ["launchctl", "load", str(plist_path)]:
                    state["loaded"] = True
                    return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
                if args == ["launchctl", "start", label]:
                    self.assertTrue(state["loaded"])
                    state["pid"] = 5678
                    return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
                raise AssertionError(f"unexpected subprocess call: {args}")

            with patch("control.api.subprocess.run", side_effect=run):
                backend.start(service)

            self.assertEqual(state["pid"], 5678)
            self.assertLess(
                calls.index(["launchctl", "load", str(plist_path)]),
                calls.index(["launchctl", "start", label]),
            )


if __name__ == "__main__":
    unittest.main()
