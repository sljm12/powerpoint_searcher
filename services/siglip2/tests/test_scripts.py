"""Exercise launcher behavior without downloading dependencies or loading weights."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SERVICE = Path(__file__).resolve().parents[1]
REVISION = "75de2d55ec2d0b4efc50b3e9ad70dba96a7b2fa2"


class ScriptTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="siglip2 test ")
        self.addCleanup(self.temporary.cleanup)
        self.service = Path(self.temporary.name) / "services/siglip2"
        shutil.copytree(SERVICE / "scripts", self.service / "scripts")
        self.log = self.service / "launch.log"
        self.env = {**os.environ, "LAUNCH_LOG": str(self.log)}

    def run_script(self, name: str, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(self.service / "scripts" / name), *args],
            check=False, cwd="/tmp", env=self.env, text=True, capture_output=True, timeout=10,
        )

    def provision(self, backend: str) -> None:
        binary = self.service / f".venv-{backend}/bin"
        binary.mkdir(parents=True)
        launcher = binary / "vllm"
        launcher.write_text(
            '#!/usr/bin/env bash\n'
            'printf "%s\\n" "$HF_HUB_OFFLINE" "$VLLM_NO_USAGE_STATS" "$@" > "$LAUNCH_LOG"\n'
        )
        launcher.chmod(0o755)
        (self.service / "model").mkdir(exist_ok=True)
        (self.service / "model/.revision").write_text(REVISION + "\n")

    def test_missing_install_has_actionable_error(self) -> None:
        result = self.run_script("run-cpu.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("install-cpu.sh", result.stderr)

    def test_cpu_uses_local_checkpoint_offline_and_configured_port(self) -> None:
        self.provision("cpu")
        self.env["SIGLIP2_PORT"] = "8877"
        result = self.run_script("run-cpu.sh")
        self.assertEqual(result.returncode, 0, result.stderr)
        args = self.log.read_text().splitlines()
        self.assertEqual(args[:2], ["1", "1"])
        self.assertEqual(args[args.index("serve") + 1], str(self.service / "model"))
        self.assertEqual(args[args.index("--host") + 1], "127.0.0.1")
        self.assertEqual(args[args.index("--port") + 1], "8877")
        self.assertEqual(args[args.index("--dtype") + 1], "float32")
        self.assertIn("--no-enable-log-requests", args)

    def test_cuda_failure_never_launches_server(self) -> None:
        self.provision("cuda")
        python = self.service / ".venv-cuda/bin/python"
        python.write_text('#!/usr/bin/env bash\necho "CUDA unavailable" >&2\nexit 1\n')
        python.chmod(0o755)
        result = self.run_script("run-cuda.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("CUDA unavailable", result.stderr)
        self.assertFalse(self.log.exists())

    def test_wrong_revision_refuses_launch(self) -> None:
        self.provision("cpu")
        (self.service / "model/.revision").write_text("another-revision")
        result = self.run_script("run-cpu.sh")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("revision differs", result.stderr)
        self.assertFalse(self.log.exists())

    def test_profiles_keep_cpu_and_cuda_distinct(self) -> None:
        search = self.service.parent / "search"
        search.mkdir()
        shutil.copyfile(SERVICE.parent / "search/siglip2.local.example.json",
                        search / "siglip2.local.example.json")
        for backend, dtype, build in [("cpu", "float32", "cpu"), ("cuda", "float16", "cu129")]:
            subprocess.run([sys.executable, str(self.service / "scripts/create-profile.py"), backend],
                           check=True, capture_output=True, timeout=10)
            profile = json.loads((self.service / f"profiles/{backend}.json").read_text())
            self.assertEqual(profile["server"], f"vllm==0.23.0+{build}")
            self.assertEqual(profile["server_dtype"], dtype)
            self.assertEqual(profile["tokenizer_file"], str(self.service / "model/tokenizer.json"))
            self.assertEqual(profile["model_revision"], REVISION)


if __name__ == "__main__":
    unittest.main()
