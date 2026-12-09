"""Rendered Compose modes keep the fictional ATS out of personal operation."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(shutil.which("docker"), "Docker Compose CLI is unavailable")
class ComposeModeTests(unittest.TestCase):
    def render(self, *arguments, fixture=False, mock_scenario=None, notifications=None):
        environment = os.environ.copy()
        environment["POSTGRES_PASSWORD"] = "synthetic-compose-test-value"
        environment["MJOBS_CREDENTIAL_ENCRYPTION_KEY"] = "synthetic-base64-test-key"
        environment.pop("MJOBS_OPERATION_MODE", None)
        environment.pop("MJOBS_COMPOSE_MOCK", None)
        environment.pop("MJOBS_BROWSER_DEBUG_CAPTURE", None)
        environment.pop("COMPOSE_PROFILES", None)
        environment.pop("MJOBS_MOCK_SCENARIO", None)
        environment.pop("MJOBS_NOTIFICATIONS_ENABLED", None)
        if mock_scenario is not None:
            environment["MJOBS_MOCK_SCENARIO"] = mock_scenario
        if notifications is not None:
            environment["MJOBS_NOTIFICATIONS_ENABLED"] = notifications
        command = ["docker", "compose"]
        if fixture:
            command.extend(["--profile", "fixture"])
            environment["MJOBS_OPERATION_MODE"] = "FIXTURE"
            environment["MJOBS_COMPOSE_MOCK"] = "1"
        command.extend(["config", *arguments])
        return subprocess.run(command, cwd=ROOT, env=environment, capture_output=True,
                              text=True, timeout=30, check=True).stdout

    def test_default_personal_project_excludes_mock_service(self):
        services = self.render("--services").splitlines()
        configuration = json.loads(self.render("--format", "json"))
        self.assertNotIn("mock", services)
        api_environment = configuration["services"]["api"]["environment"]
        self.assertEqual(api_environment["MJOBS_CREDENTIAL_ENCRYPTION_KEY"], "synthetic-base64-test-key")
        self.assertNotIn("MJOBS_CREDENTIAL_ENCRYPTION_KEY", configuration["services"]["worker"]["environment"])
        self.assertIn("source-egress", configuration["services"]["api"]["networks"])
        for name in ("api", "scheduler", "worker", "source-worker", "document-worker"):
            service = configuration["services"][name]
            self.assertEqual(service["environment"]["MJOBS_OPERATION_MODE"], "PERSONAL")
            self.assertEqual(service["environment"]["MJOBS_COMPOSE_MOCK"], "0")
            self.assertNotIn("mock", service.get("depends_on", {}))

    def test_runtime_services_never_receive_bootstrap_database_credentials(self):
        services = json.loads(self.render("--format", "json"))["services"]
        for name in ("api", "scheduler", "worker", "source-worker",
                     "document-worker", "company-discovery-worker", "ai-worker"):
            with self.subTest(service=name):
                environment = services[name]["environment"]
                self.assertNotIn("MJOBS_DATABASE_URL", environment)
                self.assertNotIn("POSTGRES_PASSWORD", environment)
                self.assertEqual(environment["MJOBS_DATABASE_URL_FILE"], "/run/mjobs-database/runtime-url")
                credential_mount = next(mount for mount in services[name]["volumes"]
                                        if mount["target"] == "/run/mjobs-database")
                self.assertTrue(credential_mount["read_only"])
        self.assertIn("synthetic-compose-test-value", services["migrate"]["environment"]["MJOBS_DATABASE_URL"])

    def test_ai_worker_has_separate_queue_and_is_quiesced_for_backup_and_recovery(self):
        from cli.local_backup import WRITERS
        from cli.compose_recovery import RECOVERY_RESTART_SERVICES
        services = json.loads(self.render('--format', 'json'))['services']
        worker = services['ai-worker']
        self.assertEqual(worker['environment']['MJOBS_WORKER_QUEUE'], 'mjobs-ai')
        self.assertEqual(worker['environment']['MJOBS_CREDENTIAL_ENCRYPTION_KEY'], 'synthetic-base64-test-key')
        for name in ('scheduler', 'worker', 'source-worker', 'document-worker', 'company-discovery-worker'):
            self.assertNotIn('MJOBS_CREDENTIAL_ENCRYPTION_KEY', services[name]['environment'])
        self.assertIn('source-egress', worker['networks'])
        self.assertIn('ai-worker', WRITERS)
        self.assertIn('ai-worker', RECOVERY_RESTART_SERVICES)
        self.assertNotIn('source-egress', services['worker']['networks'])

    def test_explicit_fixture_project_includes_mock_service(self):
        services = self.render("--services", fixture=True).splitlines()
        configuration = json.loads(self.render("--format", "json", fixture=True))
        self.assertIn("mock", services)
        self.assertEqual(configuration["services"]["api"]["environment"]["MJOBS_OPERATION_MODE"], "FIXTURE")
        self.assertEqual(configuration["services"]["api"]["environment"]["MJOBS_COMPOSE_MOCK"], "1")
        self.assertEqual(configuration["services"]["mock"]["environment"]["MJOBS_MOCK_SCENARIO"], "baseline")

    def test_native_mock_scenario_is_scoped_to_fixture_service(self):
        for scenario in ("native-greenhouse", "native-lever"):
            with self.subTest(scenario=scenario):
                services = json.loads(self.render("--format", "json", fixture=True,
                                                  mock_scenario=scenario))["services"]
                self.assertEqual(services["mock"]["environment"]["MJOBS_MOCK_SCENARIO"], scenario)
                for name, service in services.items():
                    if name != "mock":
                        self.assertNotIn("MJOBS_MOCK_SCENARIO", service.get("environment", {}))

    def test_fixture_mock_uses_its_own_python_entrypoint(self):
        configuration = json.loads(self.render("--format", "json", fixture=True))
        mock = configuration["services"]["mock"]
        self.assertEqual(mock["entrypoint"], [])
        self.assertEqual(mock["command"], ["python", "-m", "fixtures.mock_server"])
        self.assertEqual(mock["healthcheck"]["test"][0], "CMD")

    def test_durable_dependencies_restart_with_runtime(self):
        configuration = json.loads(self.render("--format", "json"))
        services = configuration["services"]
        for name in ("postgres", "redis", "api", "scheduler", "worker", "source-worker", "document-worker"):
            with self.subTest(service=name):
                self.assertEqual(services[name]["restart"], "unless-stopped")
        self.assertNotIn("restart", services["migrate"])

    def test_browser_document_and_discovery_have_distinct_consumers(self):
        configuration = json.loads(self.render("--format", "json"))
        services = configuration["services"]
        queues = {name: services[name]["environment"]["MJOBS_WORKER_QUEUE"]
                  for name in ("worker", "source-worker", "document-worker")}
        self.assertEqual(queues, {"worker": "mjobs-application", "source-worker": "mjobs-discovery",
                                  "document-worker": "mjobs-document"})
        self.assertEqual(len(set(queues.values())), len(queues))
        self.assertEqual(services["scheduler"].get("networks"), {"private": None})
        self.assertIn("source-egress", services["source-worker"].get("networks", {}))

    def test_runtime_workers_receive_five_independent_concurrency_limits(self):
        configuration = json.loads(self.render("--format", "json"))
        names = {
            "MJOBS_SOURCE_COLLECTION_CONCURRENCY": "2",
            "MJOBS_COMPANY_DISCOVERY_CONCURRENCY": "1",
            "MJOBS_AI_CONCURRENCY": "1",
            "MJOBS_DOCUMENT_GENERATION_CONCURRENCY": "1",
            "MJOBS_APPLICATION_AUTOMATION_CONCURRENCY": "1",
        }
        for service_name in ("worker", "source-worker", "document-worker"):
            environment = configuration["services"][service_name]["environment"]
            with self.subTest(service=service_name):
                self.assertEqual({name: environment[name] for name in names}, names)

    def test_browser_debug_capture_is_disabled_by_default(self):
        configuration = json.loads(self.render("--format", "json"))
        for service_name in ("worker", "source-worker", "document-worker"):
            with self.subTest(service=service_name):
                self.assertEqual(
                    configuration["services"][service_name]["environment"]["MJOBS_BROWSER_DEBUG_CAPTURE"],
                    "0",
                )

    def test_browser_debug_capture_can_be_opted_in_for_runtime_workers(self):
        environment = os.environ.copy()
        environment["MJOBS_BROWSER_DEBUG_CAPTURE"] = "1"
        environment["POSTGRES_PASSWORD"] = "synthetic-compose-test-value"
        environment["MJOBS_CREDENTIAL_ENCRYPTION_KEY"] = "synthetic-base64-test-key"
        result = subprocess.run(
            ["docker", "compose", "config", "--format", "json"], cwd=ROOT,
            env=environment, capture_output=True, text=True, timeout=30, check=True,
        )
        configuration = json.loads(result.stdout)
        for service_name in ("worker", "source-worker", "document-worker"):
            with self.subTest(service=service_name):
                self.assertEqual(
                    configuration["services"][service_name]["environment"]["MJOBS_BROWSER_DEBUG_CAPTURE"],
                    "1",
                )

    def test_every_service_uses_bounded_rotating_container_logs(self):
        configuration = json.loads(self.render("--format", "json", fixture=True))
        services = configuration["services"]

        self.assertEqual(set(services), {
            "postgres", "redis", "migrate", "api", "mock", "worker",
            "scheduler", "source-worker", "document-worker",
            "company-discovery-worker",
            "ai-worker",
        })
        for name, service in services.items():
            with self.subTest(service=name):
                logging = service["logging"]
                self.assertEqual(logging["driver"], "json-file")
                self.assertEqual(logging["options"]["max-size"], "10m")
                self.assertEqual(logging["options"]["max-file"], "5")

    def test_notification_toggle_is_rendered_only_for_api(self):
        worker_services = (
            "scheduler", "worker", "source-worker", "document-worker",
            "company-discovery-worker", "ai-worker",
        )
        for configured, expected in ((None, "0"), ("1", "1")):
            with self.subTest(configured=configured):
                services = json.loads(self.render(
                    "--format", "json", notifications=configured,
                ))["services"]
                self.assertEqual(
                    services["api"]["environment"]["MJOBS_NOTIFICATIONS_ENABLED"],
                    expected,
                )
                for service_name in worker_services:
                    self.assertNotIn(
                        "MJOBS_NOTIFICATIONS_ENABLED",
                        services[service_name]["environment"],
                    )


if __name__ == "__main__":
    unittest.main()
