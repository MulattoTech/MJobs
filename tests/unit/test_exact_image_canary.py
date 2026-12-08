"""Synthetic observations exercise the planning contract without running it."""
import copy
from dataclasses import replace
import hashlib
import json
from unittest import TestCase
from unittest.mock import Mock, patch

from tools import dev_fixture_guard as guard
from tools import exact_image_canary as canary


class ApiCanaryPlanTests(TestCase):
    project = "mjobs-fixture-0123456789ab"
    token = "a" * 32
    expires = 3700
    source = {"commit": "1" * 40, "tree": "2" * 40, "archive_sha256": "3" * 64,
              "build_context_sha256": "4" * 64}
    engine = {"id": "fixture-engine", "context": "desktop-linux",
              "endpoint": "npipe:////./pipe/dockerdesktoplinuxengine"}
    images = {role: "sha256:" + digit * 64
              for role, digit in (("app", "a"), ("postgres", "b"), ("redis", "c"))}

    def setUp(self):
        self.docker = self.enterContext(patch.object(guard, "docker"))
        self.process = self.enterContext(patch.object(guard.subprocess, "run"))
        self.addCleanup(self.docker.assert_not_called)
        self.addCleanup(self.process.assert_not_called)
        self.owned = {guard.TOKEN_LABEL: self.token, guard.MODE_LABEL: "exact-image",
                      guard.EXPIRY_LABEL: str(self.expires)}
        self.labels = {**self.owned, guard.PROJECT_LABEL: self.project}
        self.config = {
            "name": self.project,
            "networks": {"private": {"name": self.project + "_private", "internal": True,
                                     "labels": self.owned}},
            "volumes": {name: {"name": self.project + "_" + name, "labels": self.owned}
                        for name in guard.VOLUMES},
            "services": {
                name: {
                    "image": self.images.get(name, self.images["app"]), "cpus": cpu,
                    "labels": self.owned, "restart": "no", "pull_policy": "never",
                    "networks": {"private": None},
                    "environment": {
                        "MJOBS_OPERATION_MODE": "FIXTURE", "MJOBS_COMPOSE_MOCK": "1",
                        "MJOBS_EXTERNAL_SUBMISSIONS_ENABLED": "0",
                        "MJOBS_MOCK_ORIGIN": "http://mock:8090",
                    },
                } for name, cpu in canary.CPU_LIMITS.items()
            },
        }
        for name, (entrypoint, command, health, mounts) in canary.SERVICE_EXECUTION.items():
            service = self.config["services"][name]
            if entrypoint is not None:
                service["entrypoint"] = list(entrypoint)
            if command is not None:
                service["command"] = list(command)
            if health is not None:
                service["healthcheck"] = {"test": list(health)}
            service["volumes"] = [
                {"type": "volume", "source": source, "target": target, "read_only": read_only}
                for source, target, read_only in sorted(mounts)
            ]

    def binding(self, config=None, *, receipt_override=None, raw_config=None, **overrides):
        config_bytes = json.dumps(self.config if config is None else config).encode()
        receipt = {
            "source": self.source, "engine": self.engine, "images": self.images,
            "config_sha256": hashlib.sha256(config_bytes).hexdigest(),
            **(receipt_override or {}),
        }
        payload = json.dumps(receipt).encode()
        approved = overrides.pop("approved_digest", hashlib.sha256(payload).hexdigest())
        return {
            "receipt_bytes": payload, "approved_digest": approved,
            "config_bytes": config_bytes if raw_config is None else raw_config,
            "source": self.source, "engine": self.engine, "local_images": self.images,
            "now": 100, **overrides,
        }

    def plan(self, config=None, **overrides):
        return canary.model_admission(
            **{"project": self.project, "token": self.token, "expires": self.expires,
               **self.binding(config, **overrides)},
        )

    def api_and_network(self):
        network = {"id": "d" * 64, "internal": True, "labels": self.labels}
        api = {"id": "e" * 64, "image": self.images["app"], "running": True, "published_ports": {},
               "labels": {**self.labels, guard.SERVICE_LABEL: "api"},
               "networks": {self.project + "_private": network["id"]}}
        return api, network

    def test_fixed_argv_for_exact_api_container_and_internal_network(self):
        plan = self.plan()
        api, network = self.api_and_network()
        record = Mock()
        record(canary.model_verifier(plan, api, network, **self.binding(now=120)))
        record.assert_called_once_with((
            "--host", self.engine["endpoint"], "exec", "--workdir", "/app", api["id"],
            "/usr/bin/env", "-i", "/usr/local/bin/python", "-E", "-s", "-B",
            "-m", "cli.mock_e2e", "--api", "http://127.0.0.1:8000",
        ))
        with self.assertRaises(TypeError):
            canary.model_verifier(plan, api, network, **self.binding(now=120),
                                  command=["external-command"])
        with self.assertRaises(ValueError):
            canary.model_verifier(replace(plan, endpoint="tcp://example.invalid:2375"), api, network,
                                  **self.binding(now=120))

    def test_verifier_revalidates_approved_endpoint_receipt_and_config(self):
        plan = self.plan()
        api, network = self.api_and_network()
        other = {**self.engine, "endpoint": "unix:///var/run/docker.sock"}
        modified_config = copy.deepcopy(self.config)
        modified_config["services"]["api"]["healthcheck"]["timeout"] = "3s"
        for label, forged, binding in (
            ("forged endpoint", replace(plan, endpoint=other["endpoint"]), self.binding()),
            ("observed engine drift", plan, self.binding(engine=other)),
            ("different approval", replace(plan, endpoint=other["endpoint"]),
             self.binding(engine=other, receipt_override={"engine": other})),
            ("incorrect approval digest", plan, self.binding(approved_digest="b" * 64)),
            ("config bytes drift", plan, self.binding(raw_config=b"{}")),
            ("forged config digest", replace(plan, config_digest="b" * 64), self.binding()),
            ("different config approval", plan, self.binding(modified_config)),
        ):
            with self.subTest(case=label), self.assertRaises(ValueError):
                canary.model_verifier(forged, api, network, **binding)

    def test_rejects_unapproved_or_drifted_receipts_images_engine_and_bytes(self):
        cases = [
            {"approved_digest": "0" * 64},
            {"source": {**self.source, "tree": "0" * 40}},
            {"engine": {**self.engine, "endpoint": "unix:///var/run/docker.sock"}},
            {"local_images": {**self.images, "redis": "sha256:" + "0" * 64}},
            {"raw_config": b"{}"},
            {"expires": self.expires + 1},
        ]
        remote = {**self.engine, "endpoint": "tcp://example.invalid:2375"}
        cases.append({"receipt_override": {"engine": remote}, "engine": remote})
        for options in cases:
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.plan(**options)

    def test_rejects_unsafe_effective_compose_even_with_matching_digests(self):
        for field, value in (
            ("ports", [{"host_ip": "127.0.0.1"}]), ("network_mode", "host"),
            ("build", {"context": "."}), ("pull_policy", "always"), ("restart", "on-failure:1"),
            ("image", "mutable:tag"), ("cpus", 1), ("volumes", [{"type": "bind", "source": "."}]),
            ("networks", {"private": None, "ui": None}),
        ):
            config = copy.deepcopy(self.config)
            config["services"]["api"][field] = value
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "Unsafe canary service"):
                self.plan(config)
        config = copy.deepcopy(self.config)
        config["networks"]["private"]["internal"] = False
        with self.assertRaisesRegex(ValueError, "only owned private networks"):
            self.plan(config)
        config = copy.deepcopy(self.config)
        config["services"]["worker"]["environment"]["MJOBS_EXTERNAL_SUBMISSIONS_ENABLED"] = "1"
        with self.assertRaisesRegex(ValueError, "Unsafe canary service"):
            self.plan(config)
        config = copy.deepcopy(self.config)
        config["services"]["api"]["environment"]["HTTPS_PROXY"] = "http://example.invalid"
        with self.assertRaisesRegex(ValueError, "Unsafe canary service"):
            self.plan(config)

    def test_rejects_service_executable_or_mount_drift_even_with_approved_digests(self):
        for name, field, value in (
            ("api", "command", ["python", "-m", "cli.synthetic_placeholder"]),
            ("api", "entrypoint", []),
            ("postgres", "command", ["postgres", "--help"]),
            ("redis", "entrypoint", []),
            ("mock", "healthcheck", {"test": ["CMD", "true"]}),
            ("worker", "healthcheck", {"test": list(canary.WORKER_HEALTH), "disable": True}),
            ("migrate", "healthcheck", {"test": ["CMD", "true"]}),
        ):
            config = copy.deepcopy(self.config)
            config["services"][name][field] = value
            with self.subTest(service=name, field=field), self.assertRaisesRegex(ValueError, "Unsafe canary service"):
                self.plan(config)
        for mount_change in ({"target": "/app"}, {"target": "/usr/local/bin"},
                             {"volume": {"subpath": "synthetic"}}, {"source": "queue"}):
            config = copy.deepcopy(self.config)
            config["services"]["api"]["volumes"][0].update(mount_change)
            with self.subTest(mount=mount_change), self.assertRaisesRegex(ValueError, "Unsafe canary service"):
                self.plan(config)
        config = copy.deepcopy(self.config)
        config["services"]["api"]["environment"]["PYTHONPATH"] = "/data/documents"
        with self.assertRaisesRegex(ValueError, "Unsafe canary service"):
            self.plan(config)

    def test_rejects_unowned_stopped_published_or_mismatched_api(self):
        for change in ({"image": self.images["redis"]}, {"published_ports": {"8000/tcp": [18741]}},
                       {"running": False}, {"id": "api"},
                       {"labels": {**self.labels, guard.SERVICE_LABEL: "worker"}},
                       {"networks": {self.project + "_private": "f" * 64}}):
            api, network = self.api_and_network()
            api.update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                canary.model_verifier(self.plan(), api, network, **self.binding(now=120))
        api, network = self.api_and_network()
        with self.assertRaises(ValueError):
            canary.model_verifier(self.plan(), api, network, **self.binding(now=self.expires))
        network["internal"] = False
        with self.assertRaises(ValueError):
            canary.model_verifier(self.plan(), api, network, **self.binding(now=120))

    def test_teardown_requires_settled_startup_and_all_resources_owned(self):
        plan = self.plan()
        api, _ = self.api_and_network()
        container = {"kind": "container", "id": api["id"], "labels": api["labels"]}
        volume = {"kind": "volume", "id": self.project + "_database", "labels": self.labels}
        network = {"kind": "network", "id": "d" * 64, "name": self.project + "_private",
                   "labels": self.labels}
        with self.assertRaisesRegex(ValueError, "startup must settle"):
            canary.model_teardown(plan, [], engine_id=self.engine["id"], startup_settled=False)
        self.assertEqual(canary.model_teardown(plan, [container, volume, network],
                                              engine_id=self.engine["id"], startup_settled=True),
                         tuple((item["kind"], item["id"]) for item in (container, volume, network)))
        for extra in (container, {**volume, "id": "other_database"},
                      {**container, "id": "f" * 64}, {**network, "id": "f" * 64},
                      {**network, "labels": {**self.labels, guard.TOKEN_LABEL: "b" * 32}}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                canary.model_teardown(plan, [container, volume, network, extra],
                                      engine_id=self.engine["id"], startup_settled=True)
