from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from release_plan import changed_paths, components_for_paths, release_plan


class ReleasePlanTests(unittest.TestCase):
    def test_documentation_does_not_build_images(self):
        self.assertEqual(components_for_paths(["README.md", "docs/aws-ecs-cicd.md"]), [])

    def test_application_change_does_not_rebuild_gpu_image(self):
        self.assertEqual(components_for_paths(["frontend/src/app/App.tsx", "src/main/App.java"]), ["app"])

    def test_kubernetes_manifest_change_deploys_application(self):
        self.assertEqual(components_for_paths(["infra/aws/kubernetes.py"]), ["app"])

    def test_ai_code_and_shared_embedding_select_ai(self):
        self.assertEqual(components_for_paths(["ai-server/services/catalog_frame.py"]), ["ai"])
        self.assertEqual(components_for_paths(["embedding/clip_core.py"]), ["ai"])

    def test_build_pipeline_change_initializes_both_images(self):
        self.assertEqual(components_for_paths([".github/workflows/deploy-ecs.yml"]), ["app", "ai"])
        self.assertEqual(components_for_paths([".dockerignore"]), ["app", "ai"])

    def test_manual_all_accepts_ai_digest_without_skipping_application(self):
        digest = "sha256:" + "a" * 64
        plan = release_plan("workflow_dispatch", {"inputs": {"component": "all", "camera": "true", "built_camera_digest": digest}}, "b" * 40)
        self.assertEqual(plan["components"], ["app", "ai"])
        self.assertEqual(plan["built_camera_digest"], digest)

    def test_manual_non_camera_ai_is_preserved(self):
        plan = release_plan("workflow_dispatch", {"inputs": {"component": "ai", "camera": "false"}}, "b" * 40)
        self.assertEqual(plan["components"], ["ai"])
        self.assertFalse(plan["camera"])

    def test_invalid_manual_digest_or_component_fails(self):
        for inputs in [{"component": "invalid"}, {"component": "app", "built_camera_digest": "sha256:" + "a" * 64},
                       {"component": "ai", "built_camera_digest": "not-a-digest"},
                       {"component": "ai", "camera": "false", "built_camera_digest": "sha256:" + "a" * 64}]:
            with self.subTest(inputs=inputs), self.assertRaises(ValueError):
                release_plan("workflow_dispatch", {"inputs": inputs}, "b" * 40)

    def test_new_branch_or_missing_before_builds_both_camera_images(self):
        for before in [None, "", "0" * 40]:
            plan = release_plan("push", {"before": before}, "b" * 40)
            self.assertEqual(plan["components"], ["app", "ai"])
            self.assertTrue(plan["camera"])

    def test_full_push_range_includes_earlier_ai_commit_and_deletions(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            def git(*args):
                return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()
            def commit(path, content):
                target = root / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                git("add", "--", path)
                git("-c", "user.name=CI", "-c", "user.email=ci@example.invalid", "commit", "--no-gpg-sign", "-m", "fixture")
                return git("rev-parse", "HEAD")
            git("init")
            before = commit("ai-server/obsolete.py", "old")
            commit("ai-server/main.py", "new")
            (root / "ai-server/obsolete.py").unlink()
            git("add", "-u")
            head = commit("frontend/src/app.ts", "new")
            paths = changed_paths(before, head, root)
            self.assertIn("ai-server/obsolete.py", paths)
            self.assertIn("ai-server/main.py", paths)
            self.assertEqual(release_plan("push", {"before": before}, head, root)["components"], ["app", "ai"])
            self.assertIsNone(changed_paths("a" * 40, head, root))


if __name__ == "__main__":
    unittest.main()
